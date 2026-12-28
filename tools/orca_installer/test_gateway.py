"""Run with the deployed embedded Python. No external account, user data or remote connection."""

import asyncio
import json
import os
import socket
import sys
import tempfile
from pathlib import Path

ROOT = Path(sys.executable).resolve().parent.parent
sys.path.insert(0, str(ROOT / "runtime"))
sys.path.insert(0, str(ROOT / "src"))
from aiohttp import web  # noqa: E402 - isolated runtime path is configured above

from onebot_fleet.gateway import GatewayCore  # noqa: E402 - isolated runtime path is configured above


def free():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class DemoBot:
    def __init__(self, config):
        self.config = config

    async def workspace(self, name):
        assert name == "Sample"
        return "sample-workspace"

    async def launch(self, work):
        return "sample-chat"

    async def chats(self, bot):
        return {}

    async def verify(self, *args):
        return None

    async def send(self, chat, text):
        assert text == "hello"
        return "sample-request", text, "marker"

    async def wait(self, *args):
        return True

    async def read(self, *args):
        return "pong"


async def until(fn, task):
    async with asyncio.timeout(15):
        while not fn():
            if task.done():
                await task
            await asyncio.sleep(0.05)


async def exercise(tmp):
    os.environ["ONEBOT_FLEET_DATA"] = str(tmp)
    one, admin, gateway = free(), free(), free()
    profile = dict(
        version=1,
        standalone=True,
        base=[3001, 6099],
        owner="20001",
        logical="onebot-fleet",
        ledger=str(tmp / "state.sqlite3"),
        program=str(tmp / "demo"),
        gateway=gateway,
        reserved=[gateway],
        orca=str(tmp / "orca.exe"),
        pool=[],
    )
    (tmp / "pool.json").write_text(json.dumps(profile))
    import desktop as d
    import personal_runtime as rt

    assert not d.ROLES
    role = d.accounts.append(tmp, d.PROFILE, "10001", set(), [one, admin])
    d.PROFILE, d.ROLES = d.accounts.load(tmp)
    bots = [dict(id="sample", name="Sample", agent="codex", group=False)]
    policy = rt.access.validate(rt.access.new_policy("sample"), "20001", bots, {"10001"})
    d.accounts.atomic(tmp / "bots.json", bots)
    d.accounts.atomic(tmp / "access.json", policy)
    gw, cfg, policy, targets = rt.current_plan()
    assert len(gw.routes) == 1 and len(gw.fleet.accounts) == 1 and not gw.fleet.allowed_groups
    inbox = []
    wires = []

    async def endpoint(request):
        s = web.WebSocketResponse()
        await s.prepare(request)
        wires.append(s)
        async for msg in s:
            body = msg.json()
            method = body["action"]
            if method == "get_login_info":
                data = {"user_id": 10001, "nickname": "Sample account"}
            elif method == "get_status":
                data = {"online": True, "good": True}
            elif method == "send_private_msg":
                assert str(body["params"]["user_id"]) == "20001"
                inbox.append(body["params"]["message"])
                data = {"message_id": 195}
            else:
                raise AssertionError(method)
            await s.send_json(dict(status="ok", retcode=0, echo=body["echo"], data=data))
        return s

    app = web.Application()
    app.router.add_get("/", endpoint)
    server = web.AppRunner(app)
    await server.setup()
    await web.TCPSite(server, "127.0.0.1", one).start()

    class Fixture(rt.LocalCore):
        _make_connection = staticmethod(GatewayCore._make_connection)

    api = "demo-session-" * 5
    core = Fixture(gw, {rt.APP_KEY: api, d.reference(role): "demo-controller-" * 4})
    core.policy, core.bots, core.owner = policy, targets, d.OWNER
    status = rt.Status(tmp)
    core._lock = rt.FirstUseLock(core._lock, lambda: rt.cold_start(d.LEDGER, tmp))
    task = asyncio.create_task(rt.bridge(core, cfg, status, api, {role: "10001"}, factory=DemoBot))
    try:
        await until(lambda: status.data.get("stage") == "ready", task)
        assert len(wires) == 1
        await wires[0].close()
        await until(lambda: len(wires) == 2 and core._connections["10001"].healthy, task)
        assert wires[0].closed and not wires[1].closed
        print("PASS closed WebSocket reconnected, identity rechecked, one active socket")

        def event(actor, num):
            return dict(
                post_type="message",
                message_type="private",
                user_id=actor,
                self_id=10001,
                time=10001,
                message_id=num,
                message=[{"type": "text", "data": {"text": "hello"}}],
            )

        await wires[-1].send_json(event(20002, 100))
        await until(lambda: (tmp / "requests.json").exists(), task)
        assert not inbox
        await wires[-1].send_json(event(20001, 101))
        await wires[-1].send_json(event(20001, 101))
        await until(lambda: status.data["sent"] == 1, task)
        await asyncio.sleep(0.4)
        assert len(inbox) == 1 and "pong" in str(inbox[0])
        assert status.data["slots"][role]["sent"] == 1 and status.data["slots"][role]["received"] == 1
        d.accounts.atomic(tmp / "stop.request", os.getpid())
        assert await asyncio.wait_for(task, 10) == "stopped"
        assert not d.busy(Path(str(d.LEDGER) + ".lock"))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await server.cleanup()
    print(
        "PASS clean bootstrap, sample profile, first ledger, gate, duplicate delivery prevention, ACK, stop"
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        asyncio.run(exercise(Path(temp)))
