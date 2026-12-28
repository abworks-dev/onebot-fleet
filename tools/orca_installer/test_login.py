"""Exercise login states without reading a real code, network, user directory or QQ process."""

import io
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[2] / "orca_plugin_onebot_fleet/runtime"
sys.path.insert(0, str(HERE))
with TemporaryDirectory() as base:
    root = Path(base)
    os.environ["ONEBOT_FLEET_DATA"] = base
    account = "10001"
    profile = dict(
        version=1,
        standalone=True,
        owner="20001",
        gateway=18793,
        reserved=[18793],
        base=[3001, 6099],
        program=str(root),
        ledger=str(root / "store"),
        pool=[dict(key="slot", number=account, ws=3003, ui=6101)],
    )
    (root / "pool.json").write_text(json.dumps(profile))
    import desktop as d
    import managed_napcat as m

    folder = d.root_of("slot")
    (folder / "operations").mkdir(parents=True)
    (folder / "app/napcat/cache").mkdir(parents=True)
    work = folder / "app/napcat"
    assert m.environment(work, 6101)["NAPCAT_QQ_DATA_DIR"] == str(folder / "qq-data")
    assert "NAPCAT_QQ_DATA_DIR" not in m.environment(work, 6101, False)
    stages = []
    m.classify(
        io.BytesIO("等待网络连接...irrelevant\n二维码已保存到 /not-a-real-value\n无法重复登录\n".encode()),
        stages,
    )
    assert stages == ["network", "saved", "duplicate"]
    start = datetime.now().astimezone()
    meta = {"runtime_started_at": start.isoformat()}
    assert d.login_hint(meta, "none", False) == "waiting"
    meta["runtime_started_at"] = (start - timedelta(seconds=30)).isoformat()
    assert d.login_hint(meta, "none", False) == "no_code"
    meta["phases"] = ["network"]
    assert d.login_hint(meta, "none", False) == "network"
    assert d.login_hint(meta, "qr", False) == "qr"
    meta["phases"] = stages
    assert d.login_hint(meta, "qr", False) == "duplicate"
    assert d.login_hint(meta, "login", False) == "initializing"
    assert d.login_hint(meta, "none", True) == ""
    rows = [(6101, "127.0.0.1", 2, 42, 0)]
    with (
        patch.object(d, "busy", return_value=True),
        patch.object(d, "process_path", return_value=root / "node.exe"),
        patch.object(d, "active_session", return_value=meta),
    ):
        state = d.inspect_role("slot", rows)
        assert state["renew"] and not state["ws"] and not state["ui"]
        assert not d.inspect_role("slot", rows + [(3003, "127.0.0.1", 2, 42, 0)])["renew"]
        assert not d.inspect_role("slot", rows + [(3003, "127.0.0.1", 5, 42, 6001)])["renew"]
        meta["login_confirmed_from_log"] = True
        assert not d.inspect_role("slot", rows)["renew"]
    print(
        "PASS isolated account, sanitized phases, wait timeout, duplicate, port/connection/login retry gates"
    )
