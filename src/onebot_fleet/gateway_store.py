"""One event-loop owner under the Fleet instance lock. No awaits inside transactions."""

from __future__ import annotations

import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

SCHEMA_VERSION = 1
EXECUTING = {"accepted", "running", "waiting_input"}
DISPATCHED = {"dispatching", "dispatched"}
ACTIVE = EXECUTING | DISPATCHED
TERMINAL = {"completed", "failed", "cancelled", "denied", "expired", "uncertain"}


class Rejected(Exception):
    def __init__(self, status=409, code="invalid_transition"):
        self.status = status
        self.code = code


# Preserve the original v1 SQL verbatim, including whitespace stored by SQLite.
_SCHEMA = (
    (
        "table",
        "tasks",
        "tasks",
        """CREATE TABLE tasks(
                    id TEXT PRIMARY KEY, app TEXT NOT NULL, anchor TEXT NOT NULL UNIQUE,
                    binding TEXT NOT NULL, session TEXT NOT NULL, target TEXT NOT NULL,
                    policy TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL,
                    state TEXT NOT NULL, reason TEXT, result TEXT)""",
    ),
    (
        "index",
        "schedule",
        "tasks",
        """CREATE INDEX schedule ON tasks(app,state,created)""",
    ),
    (
        "index",
        "deadlines",
        "tasks",
        """CREATE INDEX deadlines ON tasks(expires) WHERE state IN
                   ('queued','dispatching','dispatched','accepted','running','waiting_input')""",
    ),
    (
        "table",
        "deliveries",
        "deliveries",
        """CREATE TABLE deliveries(
                    app TEXT NOT NULL, reply_id TEXT NOT NULL, task_id TEXT NOT NULL,
                    digest TEXT NOT NULL, state TEXT NOT NULL, message_id TEXT,
                    PRIMARY KEY(app,reply_id), UNIQUE(task_id,digest))""",
    ),
)


def _check(db):
    objects = db.execute("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != SCHEMA_VERSION or sorted(map(tuple, objects)) != sorted(_SCHEMA):
        raise ValueError("unsupported gateway schema")


class GatewayStore:
    def __init__(self, path):
        self.db = db = sqlite3.connect(path, timeout=1)
        db.row_factory = sqlite3.Row
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                _check(db)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            if not version:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    for _, _, _, ddl in _SCHEMA:
                        db.execute(ddl)
                    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self.recover()
        except BaseException:
            db.close()
            raise

    def close(self):
        self.db.close()

    @staticmethod
    def status(path):
        with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
            _check(db)
            return {
                table: dict(db.execute(f"SELECT state,count(*) FROM {table} GROUP BY state"))
                for table in ("tasks", "deliveries")
            }

    def recover(self):
        with self.db as db:
            db.execute("""UPDATE tasks SET state='uncertain',reason='interrupted'
                WHERE state IN ('dispatching','dispatched','accepted','running','waiting_input')""")
            db.execute("UPDATE deliveries SET state='uncertain' WHERE state IN ('pending','sending')")
        self.expire()

    def expire(self):
        with self.db as db:
            db.execute(
                """UPDATE tasks SET state=CASE WHEN state='queued' THEN 'expired' ELSE 'uncertain' END,
                reason='deadline' WHERE state IN ('queued','dispatching','dispatched','accepted','running','waiting_input')
                AND (expires<=? OR created>?)
                AND NOT EXISTS (SELECT 1 FROM deliveries
                    WHERE task_id=tasks.id AND state IN ('pending','sending'))""",
                (time.time(), time.time()),
            )

    def enqueue(self, *, app, anchor, binding, session, target, policy, created, expires, limit, denial=None):
        task_id = uuid.uuid4().hex
        with self.db as db:
            db.execute("BEGIN IMMEDIATE")
            if (
                not denial
                and db.execute(
                    "SELECT COUNT(*) FROM tasks WHERE app=? AND state='queued'", (app,)
                ).fetchone()[0]
                >= limit
            ):
                denial = "queue_full"
            db.execute(
                """INSERT INTO tasks(id,app,anchor,binding,session,target,policy,created,expires,state,reason)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    task_id,
                    app,
                    anchor,
                    binding,
                    session,
                    target,
                    policy,
                    created,
                    expires,
                    "denied" if denial else "queued",
                    denial,
                ),
            )
        return task_id

    def task(self, app, task_id):
        row = self.db.execute("SELECT * FROM tasks WHERE app=? AND id=?", (app, task_id)).fetchone()
        if row is None:
            raise Rejected(404, "not_found")
        return row

    def candidates(self, app, concurrency):
        active = self.db.execute(
            """SELECT session FROM tasks WHERE app=? AND
            state IN ('dispatching','dispatched','accepted','running','waiting_input')""",
            (app,),
        ).fetchall()
        slots = concurrency - len(active)
        if slots <= 0:
            return []
        busy = {row["session"] for row in active}
        selected = []
        for row in self.db.execute(
            "SELECT * FROM tasks WHERE app=? AND state='queued' ORDER BY created,rowid", (app,)
        ):
            if row["session"] not in busy:
                selected.append(row)
                busy.add(row["session"])
                if len(selected) >= slots:
                    break
        return selected

    def move(self, row, state, *, reason=None, result=None):
        with self.db as db:
            if not db.execute(
                "UPDATE tasks SET state=?,reason=?,result=? WHERE id=? AND state=?",
                (state, reason, result, row["id"], row["state"]),
            ).rowcount:
                raise Rejected()
        return self.task(row["app"], row["id"])

    def interrupted(self, app):
        with self.db as db:
            db.execute(
                """UPDATE tasks SET state='uncertain',reason='disconnected'
                WHERE app=? AND state IN ('dispatching','dispatched')""",
                (app,),
            )

    def busy(self, task_id):
        return (
            self.db.execute(
                "SELECT 1 FROM deliveries WHERE task_id=? AND state IN ('pending','sending')", (task_id,)
            ).fetchone()
            is not None
        )

    def delivery(self, app, reply_id):
        return self.db.execute(
            "SELECT * FROM deliveries WHERE app=? AND reply_id=?", (app, reply_id)
        ).fetchone()

    def reserve(self, row, reply_id, digest, limit):
        with self.db as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.task(row["app"], row["id"])
            if (
                current["state"] not in EXECUTING
                or not current["created"] <= time.time() < current["expires"]
            ):
                raise Rejected()
            replies = db.execute(
                "SELECT state,digest FROM deliveries WHERE task_id=?", (row["id"],)
            ).fetchall()
            if len(replies) >= limit or any(r["state"] != "sent" or r["digest"] == digest for r in replies):
                raise Rejected(409, "reply_conflict")
            db.execute(
                """INSERT INTO deliveries(app,reply_id,task_id,digest,state,message_id)
                VALUES(?,?,?,?,'pending',NULL)""",
                (row["app"], reply_id, row["id"], digest),
            )

    def sending(self, app, reply_id):
        with self.db as db:
            if not db.execute(
                "UPDATE deliveries SET state='sending' WHERE app=? AND reply_id=? AND state='pending'",
                (app, reply_id),
            ).rowcount:
                raise Rejected()

    def finish(self, app, reply_id, state, message_id=None, *, complete=False):
        with self.db as db:
            delivery = self.delivery(app, reply_id)
            if (
                delivery["state"] != "sending"
                or state not in {"sent", "uncertain", "failed"}
                or (state == "sent") != bool(message_id)
            ):
                raise Rejected()
            db.execute(
                "UPDATE deliveries SET state=?,message_id=? WHERE app=? AND reply_id=?",
                (state, message_id, app, reply_id),
            )
            if state != "sent" or complete:
                db.execute(
                    """UPDATE tasks SET state=?,reason=? WHERE id=? AND state IN ('accepted','running','waiting_input')""",
                    (
                        "completed" if state == "sent" else state,
                        None if state == "sent" else "reply_" + state,
                        delivery["task_id"],
                    ),
                )
        return self.delivery(app, reply_id)
