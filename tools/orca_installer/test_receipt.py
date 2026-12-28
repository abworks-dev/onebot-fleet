"""Local fixture for failure containment. No network, real accounts, or production database."""

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "orca_plugin_onebot_fleet/runtime"))
sys.path.insert(0, str(root / "src"))


async def test(folder):
    os.environ["ONEBOT_FLEET_DATA"] = str(folder)
    raw = dict(
        version=1,
        base=[3001, 6099],
        owner="20001",
        gateway=18793,
        ledger=str(folder / "s"),
        orca="orca.exe",
        pool=[],
        reserved=[18793],
    )
    (folder / "pool.json").write_text(json.dumps(raw))
    import personal_runtime as rt

    cli = rt.MarkedCLI(
        SimpleNamespace(executable=Path("orca.exe"), agent="codex", bot_ids={}, token_env="SYNTHETIC_TEST")
    )
    cli._call = AsyncMock(
        return_value=(
            0,
            dict(status="accepted", receipt=dict(kind="chat", orcaSessionId="mock", requestId="request")),
        )
    )
    _, prompt, marker = await cli.send("mock", "hello")
    assert marker in prompt.splitlines()[0] and prompt.endswith("hello")
    cli._call = AsyncMock(
        return_value=(
            0,
            dict(
                orcaSessionId="mock",
                kind="chat",
                state="idle",
                entries=[
                    dict(kind="message", role="user", text=prompt),
                    dict(kind="message", role="assistant", text=marker + "\nconfirmed"),
                ],
            ),
        )
    )
    assert await cli.read("mock", prompt, marker) == "confirmed"
    with rt.ReceiptStore(folder / "isolated.sqlite3") as store:

        def populate(event, session, delivery):
            store.claim("orca", dict(event_id=event, session_id=session, expires_at=time.time() + 60), "mock")
            store.bind(event, "ws", "chat" + event)
            store.update(event, host="waiting", request="req" + event, delivery=delivery)
            store.interrupt(event)

        populate("e1", "s1", "idle")
        cli = AsyncMock()
        cli.workspace.return_value = "other"
        cli.wait.return_value = True
        assert not await store.confirm_idle("orca", "mock", "s1", cli)
        cli.workspace.return_value = "ws"
        cli.wait.return_value = False
        assert not await store.confirm_idle("orca", "mock", "s1", cli)
        assert store.blocked("orca", "mock", "s1")
        cli.wait.return_value = True
        assert await store.confirm_idle("orca", "mock", "s1", cli)
        assert not store.blocked("orca", "mock", "s1")
        assert store.job("e1")["state"] == "uncertain"
        assert not store.claim(
            "orca", dict(event_id="e1", session_id="s1", expires_at=time.time() + 60), "mock"
        )
        populate("e2", "s2", "sending")
        assert not await store.confirm_idle("orca", "mock", "s2", cli)
        cli.send.assert_not_called()
        cli.read.assert_not_called()
    print("PASS proven terminal host only; uncertain delivery and wrong workspace stay blocked; no replay")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(test(Path(tmp)))
