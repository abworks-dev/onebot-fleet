"""Single-owner durable associations for the Alma loopback bridge.

Never store message bodies or credentials.
"""

from __future__ import annotations

import sqlite3

from .gateway_client import reply_id
from .lock import InstanceLock

_SCHEMA = (
    """CREATE TABLE events(
        event TEXT PRIMARY KEY, anchor TEXT UNIQUE NOT NULL, app TEXT NOT NULL,
        session TEXT NOT NULL, chat_id TEXT NOT NULL, kind TEXT NOT NULL,
        sender TEXT NOT NULL, account TEXT NOT NULL, expires REAL NOT NULL,
        reply TEXT UNIQUE NOT NULL, state TEXT NOT NULL,
        handoff TEXT NOT NULL DEFAULT 'pushed', delivery TEXT NOT NULL DEFAULT 'idle',
        reply_digest TEXT, message_id TEXT)""",
)

_HANDOFF_STATES = {
    "queued": ("queued", "handed_off"),
    "waiting": ("waiting", "waiting"),
    "ignored": ("ignored", "closed"),
    "busy": ("busy", "failed"),
    "duplicate": ("duplicate", "closed"),
    "unknown": ("uncertain", "uncertain"),
}


class BridgeConflict(RuntimeError):
    """Raised when an anchor transition or reply digest conflicts with durable state."""


class AlmaBridgeStore:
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
                raise ValueError("incompatible Alma bridge state")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                if not version:
                    for ddl in _SCHEMA:
                        db.execute(ddl)
                    db.execute("PRAGMA user_version=1")
                db.execute(
                    """UPDATE events SET state='uncertain',
                    handoff=CASE WHEN handoff='pushed' THEN 'uncertain' ELSE handoff END,
                    delivery=CASE WHEN delivery='sending' THEN 'uncertain' ELSE delivery END
                    WHERE state IN ('active','handed_off','waiting') OR delivery='sending'"""
                )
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

    def claim(self, app, event, *, anchor, chat_id, kind, sender, account):
        key = event["event_id"]
        with self.db as db:
            return bool(
                db.execute(
                    """INSERT INTO events(
                        event,anchor,app,session,chat_id,kind,sender,account,expires,reply,state
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,'active')
                    ON CONFLICT(event) DO NOTHING""",
                    (
                        key,
                        anchor,
                        app,
                        event["session_id"],
                        chat_id,
                        kind,
                        sender,
                        account,
                        event["expires_at"],
                        reply_id(key),
                    ),
                ).rowcount
            )

    def by_anchor(self, anchor):
        return self.db.execute("SELECT * FROM events WHERE anchor=?", (anchor,)).fetchone()

    def by_event(self, event_id):
        return self.db.execute("SELECT * FROM events WHERE event=?", (event_id,)).fetchone()

    def record_handoff(self, anchor, status):
        if status not in _HANDOFF_STATES:
            raise ValueError("invalid handoff status")
        handoff, state = _HANDOFF_STATES[status]
        with self.db as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM events WHERE anchor=?", (anchor,)).fetchone()
            if row is None:
                return None
            if row["handoff"] == handoff and row["state"] == state:
                return row
            if row["handoff"] != "pushed" or row["state"] != "active":
                raise BridgeConflict("handoff_conflict")
            db.execute(
                "UPDATE events SET handoff=?,state=? WHERE anchor=? AND handoff='pushed' AND state='active'",
                (handoff, state, anchor),
            )
            return db.execute("SELECT * FROM events WHERE anchor=?", (anchor,)).fetchone()

    def interrupt_pushed(self):
        with self.db as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT event FROM events WHERE handoff='pushed' AND state='active'").fetchall()
            if rows:
                db.execute(
                    """UPDATE events SET handoff='uncertain', state='uncertain'
                    WHERE handoff='pushed' AND state='active'"""
                )
            return [r["event"] for r in rows]

    def mark_uncertain_event(self, event_id):
        with self.db as db:
            db.execute(
                """UPDATE events SET state='uncertain',
                handoff=CASE WHEN handoff='pushed' THEN 'uncertain' ELSE handoff END,
                delivery=CASE WHEN delivery='sending' THEN 'uncertain' ELSE delivery END
                WHERE event=? AND state IN ('active','handed_off','waiting')""",
                (event_id,),
            )

    def mark_closed(self, anchor, state):
        if state not in ("closed", "failed", "expired", "uncertain"):
            raise ValueError("invalid terminal state")
        with self.db as db:
            db.execute(
                """UPDATE events SET state=?
                WHERE anchor=? AND state IN ('active','handed_off','waiting') AND delivery='idle'""",
                (state, anchor),
            )

    def begin_delivery(self, anchor, digest):
        with self.db as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM events WHERE anchor=?", (anchor,)).fetchone()
            if row is None:
                return None
            if (
                row["state"] not in ("handed_off", "waiting")
                or row["handoff"] not in ("queued", "waiting")
                or row["delivery"] != "idle"
            ):
                raise BridgeConflict("not_replyable")
            db.execute(
                """UPDATE events SET delivery='sending', reply_digest=?
                WHERE anchor=? AND delivery='idle'""",
                (digest, anchor),
            )
            return db.execute("SELECT * FROM events WHERE anchor=?", (anchor,)).fetchone()

    def finish_delivery(self, anchor, delivery_state, message_id=None):
        if delivery_state not in ("sent", "failed", "uncertain"):
            raise ValueError("invalid delivery state")
        if (delivery_state == "sent") != bool(message_id):
            raise ValueError("sent requires message_id")
        final_state = "completed" if delivery_state == "sent" else delivery_state
        with self.db as db:
            db.execute(
                """UPDATE events SET delivery=?, message_id=?, state=?
                WHERE anchor=? AND delivery='sending'""",
                (delivery_state, message_id, final_state, anchor),
            )
            return db.execute("SELECT * FROM events WHERE anchor=?", (anchor,)).fetchone()
