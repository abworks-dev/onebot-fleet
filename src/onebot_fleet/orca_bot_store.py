"""Single-owner durable associations. Never store message bodies or credentials."""

import sqlite3

from .gateway_client import reply_id
from .lock import InstanceLock

_SCHEMA = (
    """CREATE TABLE chats(
        app TEXT, workspace TEXT, bot TEXT, session TEXT, chat TEXT UNIQUE NOT NULL,
        PRIMARY KEY(app, workspace, bot, session))""",
    """CREATE TABLE jobs(
        event TEXT PRIMARY KEY, app TEXT NOT NULL, session TEXT NOT NULL, bot TEXT NOT NULL,
        expires REAL NOT NULL, reply TEXT UNIQUE NOT NULL, state TEXT NOT NULL,
        workspace TEXT, chat TEXT, request TEXT UNIQUE, operation TEXT,
        host TEXT NOT NULL DEFAULT 'idle', delivery TEXT NOT NULL DEFAULT 'idle', message_id TEXT)""",
)


class OrcaStore:
    def __init__(self, path):
        self.path = path.resolve()
        self.lock = InstanceLock(str(self.path) + ".lock")

    def __enter__(self):
        self.lock.acquire()
        try:
            self.db = db = sqlite3.connect(self.path, timeout=1)
            db.row_factory = sqlite3.Row
            version = db.execute("PRAGMA user_version").fetchone()[0]
            schema = [
                r[0] for r in db.execute("SELECT sql FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'")
            ]
            if (version or schema) and (version != 1 or sorted(schema) != sorted(_SCHEMA)):
                raise ValueError("incompatible Orca state")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                if not version:
                    for ddl in _SCHEMA:
                        db.execute(ddl)
                    db.execute("PRAGMA user_version=1")
                db.execute("""UPDATE jobs SET state='uncertain',
                    host=CASE WHEN host IN ('launching','sending','waiting') THEN 'uncertain' ELSE host END,
                    delivery=CASE WHEN delivery='sending' THEN 'uncertain' ELSE delivery END
                    WHERE state='active'""")
            return self
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_):
        try:
            if hasattr(self, "db"):
                self.db.close()
        finally:
            self.lock.release()

    def claim(self, app, event, bot):
        key = event["event_id"]
        with self.db as db:
            return bool(
                db.execute(
                    """INSERT INTO jobs(event,app,session,bot,expires,reply,state)
                VALUES(?,?,?,?,?,?,'active') ON CONFLICT(event) DO NOTHING""",
                    (key, app, event["session_id"], bot, event["expires_at"], reply_id(key)),
                ).rowcount
            )

    def job(self, key):
        return self.db.execute("SELECT * FROM jobs WHERE event=?", (key,)).fetchone()

    def update(self, key, **values):
        if not values or values.keys() - {
            "host",
            "state",
            "workspace",
            "chat",
            "request",
            "delivery",
            "message_id",
            "operation",
        }:
            raise ValueError("invalid job update")
        fields = ",".join(f"{field}=?" for field in values)
        with self.db as db:
            if not db.execute(
                f"UPDATE jobs SET {fields} WHERE event=? AND state='active'", (*values.values(), key)
            ).rowcount:
                raise RuntimeError("inactive job")

    def interrupt(self, key):
        row = self.job(key)
        if row["state"] == "active":
            self.update(
                key,
                state="uncertain",
                host="uncertain" if row["host"] in ("launching", "sending", "waiting") else row["host"],
                delivery="uncertain" if row["delivery"] == "sending" else row["delivery"],
            )

    def lookup(self, app, workspace, bot, session):
        args = (app, workspace, bot, session)
        row = self.db.execute(
            """SELECT chat FROM chats WHERE app=? AND workspace=? AND bot=? AND session=?""", args
        ).fetchone()
        return row["chat"] if row else None

    def blocked(self, app, bot, session):
        # Never re-enter a conversation while an older host operation could still be live.
        return (
            self.db.execute(
                """SELECT 1 FROM jobs WHERE app=? AND bot=? AND session=?
            AND host IN ('uncertain','launching','sending','waiting') LIMIT 1""",
                (app, bot, session),
            ).fetchone()
            is not None
        )

    def bind(self, key, workspace, chat):
        row = self.job(key)
        with self.db as db:
            db.execute(
                """INSERT INTO chats VALUES(?,?,?,?,?)""",
                (row["app"], workspace, row["bot"], row["session"], chat),
            )
            db.execute("UPDATE jobs SET workspace=?,chat=?,host='idle' WHERE event=?", (workspace, chat, key))
