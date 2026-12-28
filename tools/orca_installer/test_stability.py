"""Windows local fixtures; no live QQ, no notifications or system changes."""

import json
import os
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "orca_plugin_onebot_fleet/runtime"))


def exercise_policy():
    policy = st.Policy()
    cfg = dict(st.DEFAULT, auto=True, paused=False)
    row = dict(launch=True, running=False, ws=False, ui=False, stale=False, conflict=False)
    s = dict(
        service=dict(live=True, subscribed=True, online=[]),
        order=["one"],
        one=row,
        poolBusy=True,
        conflict=False,
        ledgers=True,
        canStart=False,
    )
    assert policy.tick(0, s, cfg, True) == (["one"], [])
    assert policy.tick(1, s, cfg) == ([], [])
    assert policy.tick(19, s, cfg) == ([], [("one", "stopped")])
    assert policy.tick(30, s, cfg) == (["one"], [])
    assert policy.tick(90, s, cfg) == ([], [])
    assert policy.tick(151, s, cfg) == (["one"], [])
    assert policy.tick(160, s, cfg) == ([], [("one", "exhausted")])
    assert policy.tick(900, s, cfg) == ([], [])
    row.update(running=True, ui=True, launch=False)
    assert policy.tick(901, s, cfg) == ([], [("one", "login")])
    assert policy.tick(950, s, cfg) == ([], [])
    row.update(ui=False, ws=True)
    s["service"]["online"] = ["one"]
    policy.tick(1000, s, cfg)
    assert policy.tick(1011, s, cfg) == ([], [("one", "restored")])
    assert policy.tick(1030, s, cfg) == ([], [])
    s.update(service={}, canStart=True, poolBusy=False)
    assert policy.tick(1200, s, dict(cfg, paused=True), True) == ([], [])
    assert policy.tick(1201, s, cfg, True) == (["gateway"], [])
    s["conflict"] = True
    assert not policy.tick(1400, s, cfg, True)[0]
    assert not policy.tick(1500, s, dict(cfg, recover=False))[0]
    s["conflict"] = False
    row.update(running=False, launch=True, ws=False)
    s.update(canStart=False)
    assert st.Policy().tick(1700, s, dict(cfg, disabled=["one"]), True) == ([], [])
    print("PASS boot, bounded retries, QR wait, one alert per incident, restored, conflicts, manual pause")


def contexts(tmp):
    import personal_runtime as rt

    from onebot_fleet.gateway_config import fingerprint

    paths = [tmp / "one.sqlite3", tmp / "two.sqlite3"]
    app_names = ["desk", "orca"]
    cfg = SimpleNamespace(state_path=paths[0], app="orca")
    event = dict(project="personal", role="chief", message={"chat_type": "private", "user_id": "20001"})

    def session(app):
        return fingerprint([app, "personal", "chief", "pool", "private", "20001", "20001"])

    event["session_id"] = session("orca")
    for n, path in enumerate(paths):
        with rt.ReceiptStore(path) as store:
            sid = session(app_names[n])
            store.claim(app_names[n], dict(event_id="e", session_id=sid, expires_at=1800000000), "Sample")
            store.bind("e", "workspace", "bound" + str(n))
            store.update("e", host="completed", state="completed", delivery="sent")
    profiles = {
        "contexts": {
            "a": {"store": str(paths[0]), "app": "desk"},
            "b": {"store": str(paths[0]), "app": "desk"},
            "c": {"store": str(paths[1]), "app": "orca"},
        }
    }
    with ExitStack() as stack:
        registered = rt.open_contexts(stack, cfg, profiles, {"a": "10001", "b": "10002", "c": "10003"})
        for role, app, path, store in registered.values():
            actual = rt.context_event(event, app, "pool", cfg.app)
            assert actual["session_id"] == session(app)
            assert store.lookup(app, "workspace", "Sample", actual["session_id"]) == (
                "bound1" if role == "c" else "bound0"
            )
    print("PASS three endpoints, two preserved chat bindings, no cross-context fallback")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        os.environ["ONEBOT_FLEET_DATA"] = str(root)
        (root / "pool.json").write_text(
            json.dumps(
                dict(
                    version=1,
                    owner="20001",
                    base=[3001, 6099],
                    pool=[],
                    gateway=18792,
                    ledger=str(root / "test"),
                    orca="orca.exe",
                    reserved=[18792],
                )
            )
        )
        import stability as st

        exercise_policy()
        contexts(root)
