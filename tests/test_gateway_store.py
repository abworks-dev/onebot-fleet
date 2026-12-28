import sqlite3
import time
from contextlib import closing

import pytest

from onebot_fleet.gateway_store import GatewayStore, Rejected


def add(store, key, limit=32, ttl=60):
    now = time.time()
    task = store.enqueue(
        app="desk",
        anchor=key,
        binding="binding",
        session="s",
        target="target",
        policy="policy",
        created=now,
        expires=now + ttl,
        limit=limit,
    )
    return store.task("desk", task)


def test_existing_and_future_schema_refused_without_ddl(tmp_path):
    for version in (0, 1, 2):
        path = tmp_path / str(version)
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE other(data)")
            db.execute(f"PRAGMA user_version={version}")
        before = path.read_bytes()
        with pytest.raises(ValueError):
            GatewayStore(path)
        assert path.read_bytes() == before
    with pytest.raises(sqlite3.OperationalError):
        GatewayStore.status(tmp_path / "missing")
    assert not (tmp_path / "missing").exists()


@pytest.mark.parametrize(
    "table,old,new",
    [
        ("tasks", "reason TEXT, result TEXT", "result TEXT, reason TEXT"),
        ("deliveries", "app TEXT NOT NULL, reply_id", "reply_id TEXT NOT NULL, app"),
        ("tasks", "id TEXT PRIMARY KEY", "id TEXT UNIQUE"),
        ("tasks", "anchor TEXT NOT NULL UNIQUE", "anchor TEXT NOT NULL"),
        ("tasks", "app TEXT NOT NULL", "app TEXT COLLATE NOCASE NOT NULL"),
        ("tasks", "expires REAL", "expires TEXT"),
        ("tasks", "result TEXT)", "result TEXT) WITHOUT ROWID"),
        ("deliveries", "PRIMARY KEY(app,reply_id)", "UNIQUE(app,reply_id)"),
        ("deliveries", "PRIMARY KEY(app,reply_id)", "PRIMARY KEY(reply_id,app)"),
        ("deliveries", ", UNIQUE(task_id,digest)", ""),
        ("deliveries", "UNIQUE(task_id,digest)", "UNIQUE(task_id,state)"),
        ("extra", "", ""),
        ("view", "", "CREATE VIEW task_view AS SELECT id FROM tasks"),
        ("trigger", "", "CREATE TRIGGER hook AFTER UPDATE ON tasks BEGIN SELECT 1; END"),
    ],
)
def test_incompatible_v1_rejected_before_recovery(tmp_path, table, old, new):
    path = tmp_path / "queue"
    with closing(GatewayStore(path)) as store:
        db = store.db
        if table == "extra":
            db.execute("CREATE TABLE extra(data)")
        elif table in {"view", "trigger"}:
            db.execute(new)
        else:
            ddl = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
            assert old in ddl
            indexes = db.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                (table,),
            ).fetchall()
            db.execute(f"DROP TABLE {table}")
            db.execute(ddl.replace(old, new))
            for (index,) in indexes:
                db.execute(index)
        store.move(add(store, "recover"), "running")
    before = path.read_bytes()
    for check in (GatewayStore.status, GatewayStore):
        with pytest.raises(ValueError, match="unsupported gateway schema"):
            check(path)
        assert path.read_bytes() == before


def test_recovery_matrix_and_atomic_delivery(tmp_path):
    path = tmp_path / "queue"
    with closing(GatewayStore(path)) as store:
        assert store.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert store.db.execute("PRAGMA synchronous").fetchone()[0] == 2
        for state in [
            "queued",
            "dispatching",
            "dispatched",
            "running",
            "waiting_input",
            "accepted",
            "cancelled",
            "completed",
            "failed",
            "denied",
        ]:
            row = add(store, state)
            store.move(row, state)
        for key in ["pending", "sending", "sent"]:
            row = store.move(add(store, key), "accepted")
            store.reserve(row, key, "content", 2)
            if key != "pending":
                store.sending("desk", key)
            if key == "sent":
                store.finish("desk", key, "sent", "99")
            with pytest.raises(Rejected):
                store.reserve(row, "other", "content", 2)
        add(store, "expired", ttl=-1)
    with closing(GatewayStore(path)) as store:
        assert [r["anchor"] for r in store.candidates("desk", 3)] == ["queued"]
        assert store.delivery("desk", "sent")["message_id"] == "99"
        assert not store.delivery("team", "sent")
        assert GatewayStore.status(path) == {
            "tasks": {
                "queued": 1,
                "uncertain": 8,
                "cancelled": 1,
                "completed": 1,
                "failed": 1,
                "denied": 1,
                "expired": 1,
            },
            "deliveries": {"uncertain": 2, "sent": 1},
        }


@pytest.mark.parametrize("state", ["pending", "sending"])
def test_expiry_waits_for_inflight_delivery(tmp_path, state):
    with closing(GatewayStore(tmp_path / "queue")) as store:
        row = store.move(add(store, "busy"), "accepted")
        store.reserve(row, "reply", "digest", 1)
        if state == "sending":
            store.sending("desk", "reply")
        idle = store.move(add(store, "idle"), "accepted")
        with store.db as db:
            db.execute("UPDATE tasks SET expires=created")
        store.expire()
        assert store.task("desk", row["id"])["state"] == "accepted"
        assert store.task("desk", idle["id"])["state"] == "uncertain"
        if state == "pending":
            store.sending("desk", "reply")
        store.finish("desk", "reply", "sent", "99")
        store.expire()
        assert store.task("desk", row["id"])["state"] == "uncertain"


def test_capacity_and_stale_claim(tmp_path):
    with closing(GatewayStore(tmp_path / "queue")) as store:
        first = add(store, "a", 1)
        assert add(store, "b", 1)["reason"] == "queue_full"
        store.move(first, "dispatching")
        with pytest.raises(Rejected):
            store.move(first, "accepted")
        add(store, "c", 1)
        assert not store.candidates("desk", 2)
        store.interrupted("desk")
        assert [row["anchor"] for row in store.candidates("desk", 2)] == ["c"]
