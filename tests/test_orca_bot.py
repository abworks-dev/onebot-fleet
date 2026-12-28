"""Offline contract fixtures aligned to Orca v1.4.323 public CLI schemas.

Nothing here invokes an installed Orca executable or reads real sessions.
"""

import asyncio
import inspect
import json
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import pytest
from test_gateway_integration import ENV, running, until

from onebot_fleet.gateway_client import GatewayClient
from onebot_fleet.orca_bot import Adapter, serve
from onebot_fleet.orca_bot_cli import OrcaCLI, OrcaError
from onebot_fleet.orca_bot_config import OrcaConfig
from onebot_fleet.orca_bot_store import OrcaStore

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "orca-bot.json"


def settings(path, **changes):
    raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    raw.update(enabled=True, state_path=str(path / "adapter.sqlite3"), executable=str(path / "orca.exe"))
    raw.update(changes)
    return raw


def simulate(args, state):
    # Matches Orca v1.4.323 public CLI JSON contracts (bot-roster, bot-chat-row,
    # agent-conversation-contracts, worktree ps, agent launch/show/send/wait/read).
    # Also runs inside an isolated Python subprocess in test_subprocess_end_to_end.
    raw_session = "demo-session-1"
    address = "orca_session_id:" + raw_session
    worktree_id = "bot-home::demo-private"
    bot = {"id": "bot-1", "name": "demo-private", "agent": "codex"}
    workspace = {
        "botHome": True,
        "bot": "demo-private",
        "botId": "bot-1",
        "worktreeId": worktree_id,
        "path": state["home"],
        "displayName": "demo-private",
    }
    chat_row = {
        "id": raw_session,
        "title": "Independent chat",
        "lastActivityAt": 1700000000000,
        "lastAsked": "",
        "lastSaid": "",
        "home": False,
        "self": False,
        "closed": False,
    }
    place = {
        "kind": "chat",
        "orcaSessionId": raw_session,
        "agent": "codex",
        "state": "idle",
        "worktreeId": worktree_id,
        "hostId": "local",
    }
    command = " ".join(args[:2])
    state.setdefault("calls", []).append(command)
    result = {}
    code = 0
    if command == "bot list":
        result = {"bots": [bot]}
    elif command == "worktree ps":
        assert args[2:] == ["--limit", "500"]
        result = {"hostScope": {"hostIds": ["local"]}, "worktrees": [workspace]}
    elif command == "bot chats":
        assert args[2:] == ["--bot", "demo-private"]
        result = {"bot": "demo-private", "chats": [chat_row] if state.get("created") else []}
    elif command == "agent launch":
        assert args[2:] == ["--agent", "codex", "--worktree", worktree_id, "--surface", "chat"]
        state["created"] = True
        result = {
            "worktreeId": worktree_id,
            "outcome": {"kind": "structured", "sessionId": raw_session},
        }
    elif command == "agent show":
        assert args[2:] == [address]
        result = {"kind": "chat", "orcaSessionId": raw_session, "places": [place]}
    elif command == "agent send":
        assert len(args) == 6 and args[2] == "--id" and args[3] == address and args[4] == "--text"
        prompt = args[5]
        state["prompt"] = prompt
        first_line = prompt.splitlines()[0]
        marker = first_line[first_line.index("[OneBotFleet ") :]
        state["marker"] = marker
        state["request"] = "req-" + str(state["calls"].count(command))
        result = {
            "status": "accepted",
            "receipt": {
                "kind": "chat",
                "orcaSessionId": raw_session,
                "requestId": state["request"],
            },
        }
    elif command == "agent wait":
        assert args[2:] == [state["request"], "--timeout", "10"]
        if state.get("timeout"):
            state["timeout"] = False
            # Real v1.4.323 timed_out receipts may omit orcaSessionId.
            result = {"requestId": state["request"], "status": "timed_out"}
            code = 2
        else:
            result = {
                "orcaSessionId": raw_session,
                "requestId": state["request"],
                "status": "done",
                "turn": "own",
                "outcome": "success",
            }
    elif command == "agent read":
        assert args[2:] == [address, "--limit", "100"]
        marker = state["marker"]
        result = {
            "orcaSessionId": raw_session,
            "kind": "chat",
            "state": "done",
            "entries": [
                {"kind": "message", "role": "assistant", "text": "old"},
                {"kind": "message", "role": "user", "text": state["prompt"]},
                {"kind": "tool", "name": "read_file", "text": "tool-output"},
                {"kind": "message", "role": "assistant", "text": "thinking..."},
                {"kind": "message", "role": "assistant", "text": f"{marker}\nreply"},
            ],
        }
    else:
        raise AssertionError(f"unexpected CLI command: {args!r}")
    return code, result


def fake_process():
    import json
    import os
    import sqlite3
    import sys
    from pathlib import Path

    root = Path(__file__).parent
    path = root / "simulated.json"
    state = json.loads(path.read_text(encoding="utf8"))
    assert "DEMO_DESK" not in os.environ and "ORCA_ENVIRONMENT" not in os.environ
    assert sys.argv[-3:] == ["--environment", "local", "--json"]
    if sys.argv[1:3] == ["agent", "wait"]:
        with sqlite3.connect(root / "adapter.sqlite3") as db:
            assert db.execute("SELECT chat,request,host FROM jobs WHERE state='active'").fetchone() == (
                "orca_session_id:demo-session-1",
                sys.argv[3],
                "waiting",
            )
    code, result = simulate(sys.argv[1:-3], state)
    path.write_text(json.dumps(state), encoding="utf8")
    print(json.dumps({"ok": True, "id": "test", "result": result, "_meta": {"runtimeId": "local"}}))
    sys.exit(code)


def subprocess_cli(tmp_path, config):
    script = tmp_path / "stub.py"
    script.write_text(
        inspect.getsource(simulate) + "\n" + inspect.getsource(fake_process) + "\nfake_process()\n",
        encoding="utf8",
    )
    (tmp_path / "simulated.json").write_text(
        json.dumps({"home": str(tmp_path), "timeout": True}), encoding="utf8"
    )
    cli = OrcaCLI(config)
    cli._read_retry_delay = 0
    cli._command = (sys.executable, "-I", "-B", "-X", "utf8", str(script))
    return cli


class Fake(OrcaCLI):
    def __init__(self, config, edit=None):
        super().__init__(config)
        self._read_retry_delay = 0
        self.state = {"home": str(config.state_path.parent), "calls": []}
        self.edit = edit

    async def _call(self, *args, timeout=25):
        code, result = simulate(list(args), self.state)
        if self.edit:
            override = self.edit(" ".join(args[:2]), result)
            if isinstance(override, int):
                code = override
        return code, result


@asynccontextmanager
async def connected(tmp_path, ports, edit=None, process=False, gateway_edit=None, **changes):
    async with running(tmp_path, ports, gateway_edit) as (core, peer, *_):
        config = OrcaConfig.from_mapping(settings(tmp_path, port=core.config.port, **changes))
        cli = subprocess_cli(tmp_path, config) if process else Fake(config, edit)
        with OrcaStore(config.state_path) as store:
            async with GatewayClient(config.port, config.token_env, ENV) as client:
                adapter = Adapter(config, client, store, cli)
                task = asyncio.create_task(adapter.run())
                try:
                    await until(lambda: "desk" in core._sockets or task.done())
                    if task.done():
                        await task
                    yield adapter, core, peer
                finally:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task


async def finished(adapter, n=1):
    def rows():
        return adapter.store.db.execute("SELECT * FROM jobs WHERE state!='active' ORDER BY rowid").fetchall()

    async with asyncio.timeout(40):
        while len(rows()) < n:
            await asyncio.sleep(0.03)
    return rows()[-1]


async def test_subprocess_end_to_end(tmp_path, unused_tcp_port_factory, monkeypatch):
    monkeypatch.setenv("DEMO_DESK", ENV["DEMO_DESK"])
    monkeypatch.setenv("ORCA_ENVIRONMENT", "remote")
    async with connected(tmp_path, unused_tcp_port_factory, process=True) as (adapter, core, peer):
        message = '你好 " --environment remote & exit'
        await peer.emit(message, bot="10002")
        job = await finished(adapter)
        assert job["host"] == "completed" and job["delivery"] == "sent" and job["message_id"] == "1"
        assert job["state"] == "completed" and job["request"] == "req-1"
        assert core.queue.task("desk", job["event"])["state"] == "completed"
        assert peer.sends == [
            (
                "10002",
                "send_private_msg",
                {"user_id": 20001, "message": [{"type": "text", "data": {"text": "reply"}}]},
            )
        ]
        state = json.loads((tmp_path / "simulated.json").read_text(encoding="utf8"))
        assert state["prompt"].endswith("\n\n" + message)
        assert state["calls"].count("agent wait") == 2 and state["calls"].count("agent send") == 1


async def test_config_off_by_default(tmp_path):
    raw = settings(tmp_path)
    del raw["enabled"]
    cfg = OrcaConfig.from_mapping(raw)
    assert not cfg.enabled
    with pytest.raises(ValueError):
        await serve(cfg, None)
    assert not cfg.state_path.exists()
    for bad in (
        {"port": True},
        {"host": "localhost"},
        {"enabled": 1},
        {"executable": "orca.exe"},
        {"executable": str(tmp_path / "orca.cmd")},
        {"concurrency": 33},
        {"token": "no"},
        {"enabled": True, "routes": []},
        {"bots": {}},
        {"routes": raw["routes"] * 2},
    ):
        with pytest.raises(ValueError):
            OrcaConfig.from_mapping(raw | bad)


def test_group_policy(tmp_path):
    raw = settings(tmp_path)
    route = raw["routes"][0]
    route.update(group="30001", chat_type="group")
    with pytest.raises(ValueError):
        OrcaConfig.from_mapping(raw)
    raw["bots"]["demo-private"] = "dedicated_low_privilege"
    cfg = OrcaConfig.from_mapping(raw)
    msg = {
        "chat_type": "group",
        "chat_id": "30001",
        "user_id": "20001",
        "text": "hello",
        "mentioned_bots": ["10001"],
    }
    event = {"project": "demo", "role": "assistant", "message": msg}
    assert cfg.authorize(event)
    for changed in (
        {"chat_id": "30002"},
        {"user_id": "10001"},
        {"mentioned_bots": []},
        {"text": "/approve"},
        {"text": [{"type": "image"}]},
        {"text": "[CQ:image]"},
        {"text": " "},
        {"chat_type": "private"},
    ):
        assert cfg.authorize(dict(event, message=msg | changed)) is None
    with pytest.raises(ValueError):
        cfg.check_capabilities(
            {
                "app": "desk",
                "permissions": ["subscribe", "reply", "report"],
                "visible_fields": ["text", "user_id", "chat_type"],
            }
        )


async def test_denied_and_recovery(tmp_path, unused_tcp_port_factory):
    async with connected(tmp_path, unused_tcp_port_factory) as (adapter, core, peer):
        await peer.emit("not allowed", user=20002)
        await peer.emit("/approve")
        await until(
            lambda: (
                core.queue.db.execute("SELECT count(*) FROM tasks WHERE state='cancelled'").fetchone()[0] == 2
            )
        )
        assert not adapter.cli.state["calls"] and not peer.sends
        await peer.emit()
        first = await finished(adapter)
        assert first["state"] == "completed"
        with pytest.raises((RuntimeError, OSError)):
            with OrcaStore(adapter.config.state_path):
                pytest.fail()
        await peer.emit("again")
        second = await finished(adapter, 2)
        assert first["chat"] == second["chat"]
        assert adapter.cli.state["calls"].count("agent launch") == 1
        assert adapter.cli.state["calls"].count("agent send") == 2
        assert not adapter.store.claim(
            "desk",
            {"event_id": first["event"], "session_id": first["session"], "expires_at": first["expires"]},
            "demo-private",
        )


def test_interrupted_store(tmp_path):
    path = tmp_path / "adapter.sqlite3"
    with OrcaStore(path) as store:
        for key in ("a", "b"):
            store.claim("desk", {"event_id": key, "session_id": key, "expires_at": 1}, "b")
        store.update("a", host="waiting", request="req")
        store.update("b", host="completed", delivery="sending")
    with OrcaStore(path) as store:
        assert store.blocked("desk", "b", "a")
        assert store.job("a")["state"] == store.job("a")["host"] == "uncertain"
        assert store.job("b")["state"] == store.job("b")["delivery"] == "uncertain"
        assert store.job("b")["host"] == "completed"
        store.db.execute("PRAGMA user_version=9")
    with pytest.raises(ValueError):
        with OrcaStore(path):
            pytest.fail()


@pytest.mark.parametrize(
    "where,change",
    [
        ("bot list", lambda r: r["bots"][0].update(hostId="remote")),
        ("bot list", lambda r: r["bots"][0].update(server="remote-1")),
        ("bot list", lambda r: r["bots"][0].update(paused=True)),
        ("bot list", lambda r: r["bots"][0].update(agent="claude")),
        ("bot list", lambda r: r.update(truncated=True)),
        ("worktree ps", lambda r: r["worktrees"].extend(r["worktrees"])),
        ("worktree ps", lambda r: r["worktrees"][0].update(botHome=False)),
        ("worktree ps", lambda r: r["worktrees"][0].update(botId="other-bot")),
        ("worktree ps", lambda r: r["worktrees"][0].update(hostId="remote")),
        ("worktree ps", lambda r: r.update(truncated=True)),
        ("agent launch", lambda r: r["outcome"].update(kind="terminal")),
        ("agent launch", lambda r: r["outcome"].update(kind="chat")),
        ("agent launch", lambda r: r.update(worktreeId="other-worktree")),
        *[
            ("bot chats", lambda r, c=c: r["chats"] and r["chats"][0].update(c))
            for c in (
                {"home": True},
                {"homeOf": "owner"},
                {"closed": True},
                {"self": True},
                {"id": "bot-group-member-room"},
            )
        ],
        ("agent show", lambda r: r["places"][0].update(worktreeId="other")),
        ("agent show", lambda r: r["places"].extend(r["places"])),
        ("agent show", lambda r: r["places"][0].update(kind="terminal")),
        ("agent send", lambda r: r.update(status="rejected")),
        ("agent send", lambda r: r["receipt"].update(kind="terminal")),
        ("agent send", lambda r: r["receipt"].update(orcaSessionId="other")),
        ("agent send", lambda r: r["receipt"].pop("requestId")),
        *[
            ("agent wait", lambda r, c=c: r.update(c))
            for c in (
                {"requestId": "other"},
                {"turn": "shared"},
                {"status": "fenced"},
                {"status": "unproven"},
                {"status": "refused"},
                {"outcome": "cancelled"},
                {"orcaSessionId": "other"},
            )
        ],
        ("agent wait", lambda r: r.pop("orcaSessionId")),
        ("agent wait", lambda r: r.pop("turn")),
        ("agent read", lambda r: r.update(state="working")),
        ("agent read", lambda r: r.update(shortened=True)),
        ("agent read", lambda r: r["entries"][1].update(text=r["entries"][1]["text"] + "!")),
        ("agent read", lambda r: r["entries"][-1].update(text="missing marker reply")),
        ("agent read", lambda r: r["entries"][-1].update(shortened=True)),
        ("agent read", lambda r: r["entries"][-1].update(text=["media"])),
        ("agent read", lambda r: r["entries"].pop(-1)),
        (
            "agent read",
            lambda r: r["entries"].__setitem__(
                -1, {"kind": "approval", "role": "assistant", "text": r["entries"][-1]["text"]}
            ),
        ),
        (
            "agent read",
            lambda r: r["entries"].__setitem__(
                -1, {"kind": "error", "role": "assistant", "text": r["entries"][-1]["text"]}
            ),
        ),
    ],
)
async def test_fail_closed(tmp_path, where, change):
    def edit(command, result):
        if command == where:
            change(result)
            if command == "agent wait" and result.get("status") in (
                "shared",
                "fenced",
                "unproven",
                "refused",
            ):
                return 1

    cli = Fake(OrcaConfig.from_mapping(settings(tmp_path)), edit)
    with pytest.raises(OrcaError):
        workspace = await cli.workspace("demo-private")
        await cli.chats("demo-private")
        chat = await cli.launch(workspace)
        await cli.verify("demo-private", workspace, chat)
        request, prompt, marker = await cli.send(chat, "hello")
        assert await cli.wait(chat, request)
        await cli.read(chat, prompt, marker)
    if where != "agent read":
        assert "agent read" not in cli.state["calls"]


async def test_v14323_real_shapes_empty_places_done_state_and_turn_boundary(tmp_path):
    """Verify real v1.4.323 shapes: empty places, done state, omitted homeOf/state, and next-user stop."""
    calls = {"read": 0}

    def edit(command, result):
        if command == "agent show":
            # Open Bot chat may have empty places (verified via bot chats) or state="done".
            result["places"] = (
                [] if len(cli.state["calls"]) % 2 else [{**result["places"][0], "state": "done"}]
            )
        elif command == "agent read":
            calls["read"] += 1
            result.pop("state", None)
            if calls["read"] == 1:
                # Simulate slight transcript flush lag before final marked assistant reply lands.
                result["entries"] = result["entries"][:-1]
            else:
                # Subsequent user turn and another assistant message must not bleed into this turn.
                result["entries"].extend(
                    [
                        {"kind": "message", "role": "user", "text": "next user message"},
                        {"kind": "message", "role": "assistant", "text": "next turn reply"},
                    ]
                )

    cli = Fake(OrcaConfig.from_mapping(settings(tmp_path)), edit)
    workspace = await cli.workspace("demo-private")
    await cli.chats("demo-private")
    chat = await cli.launch(workspace)
    await cli.verify("demo-private", workspace, chat)
    request, prompt, marker = await cli.send(chat, "hello")
    assert await cli.wait(chat, request)
    reply = await cli.read(chat, prompt, marker)
    assert reply == "reply" and calls["read"] == 2


async def test_wait_timed_out_rejects_wrong_session_and_allows_omitted(tmp_path):
    cli = Fake(OrcaConfig.from_mapping(settings(tmp_path)))
    cli.state["timeout"] = True
    workspace = await cli.workspace("demo-private")
    chat = await cli.launch(workspace)
    request, _, _ = await cli.send(chat, "hello")
    assert await cli.wait(chat, request) is False

    def wrong_session(command, result):
        if command == "agent wait":
            result["orcaSessionId"] = "other-session"
            result["status"] = "timed_out"
            return 2

    cli2 = Fake(OrcaConfig.from_mapping(settings(tmp_path)), wrong_session)
    workspace2 = await cli2.workspace("demo-private")
    chat2 = await cli2.launch(workspace2)
    req2, _, _ = await cli2.send(chat2, "hello")
    with pytest.raises(OrcaError):
        await cli2.wait(chat2, req2)


@pytest.mark.parametrize("mode,expected", [("drop", "uncertain"), ("reject", "failed")])
async def test_onebot_failure(tmp_path, unused_tcp_port_factory, mode, expected):
    async with connected(tmp_path, unused_tcp_port_factory) as (adapter, core, peer):
        peer.mode = mode
        await peer.emit()
        row = await finished(adapter)
        assert row["host"] == "completed" and row["delivery"] == row["state"] == expected
        assert len(peer.sends) == 1


@pytest.mark.parametrize("fault", ["cancel", "revoke", "expire", "lost_send", "refuse", "wrong_input"])
async def test_host_faults(tmp_path, unused_tcp_port_factory, fault):
    async with connected(tmp_path, unused_tcp_port_factory) as (adapter, core, peer):
        original = adapter.cli._call

        async def call(*args, timeout=25):
            code, result = await original(*args, timeout=timeout)
            if args[1] == "send" and fault == "lost_send":
                raise OrcaError()
            if args[1] == "wait":
                job = adapter.store.db.execute("SELECT * FROM jobs").fetchone()
                assert job["request"] == args[2]
                if fault == "cancel":
                    await adapter.client.cancel(job["event"])
                if fault == "revoke":
                    core._admission.change("10001", "pause", "test")
                    core._admission.change("10001", "allow", "test")
                if fault == "expire":
                    with core.queue.db as db:
                        db.execute("UPDATE tasks SET expires=created")
                if fault == "refuse":
                    return 1, dict(result, status="refused")
            if args[1] == "read" and fault == "wrong_input":
                result["entries"][1]["text"] = "wrong"
            return code, result

        adapter.cli._call = call
        await peer.emit()
        job = await finished(adapter)
        assert job["state"] == ("failed" if fault == "refuse" else "uncertain")
        assert not peer.sends and adapter.cli.state["calls"].count("agent send") == 1
        if fault != "wrong_input":
            assert "agent read" not in adapter.cli.state["calls"]


@pytest.mark.parametrize("module", ["onebot_fleet.orca_bot", "onebot_fleet.cli", "hermes_onebot_fleet.cli"])
def test_offline_entrypoints(module, tmp_path, monkeypatch, capsys):
    from importlib import import_module

    config = tmp_path / "test.json"
    config.write_text(json.dumps(settings(tmp_path, enabled=False)), encoding="utf8")
    argv = [module] + ([] if module.endswith("orca_bot") else ["orca-bot"])
    monkeypatch.setenv("DEMO_DESK", ENV["DEMO_DESK"])
    monkeypatch.setattr(sys, "argv", [*argv, "validate", "--config", str(config)])
    main = import_module(module).main
    main()
    assert json.loads(capsys.readouterr().out) == {"enabled": False, "valid": True, "routes": 1}
    monkeypatch.setattr(sys, "argv", [*argv, "serve", "--config", str(config)])
    with pytest.raises(SystemExit):
        main()
    assert ENV["DEMO_DESK"] not in capsys.readouterr().err
    assert not (tmp_path / "adapter.sqlite3").exists()


async def test_reconnect_pre_ack_and_lost_reply(tmp_path, unused_tcp_port_factory):
    from onebot_fleet.gateway_client import GatewayError

    async with connected(tmp_path, unused_tcp_port_factory) as (adapter, core, peer):
        before = core._sockets["desk"]
        await before.close()
        await until(lambda: core._sockets.get("desk") not in (None, before))
        call = adapter.client._request
        seen = []

        async def request(path, body=None):
            if path.endswith("/ack"):
                row = adapter.store.job(path.split("/")[-2])
                assert row["session"] and row["bot"] == "demo-private" and row["reply"]
            response = await call(path, body)
            if path == "/replies":
                seen.append(body["reply_id"])
                raise GatewayError()
            if path.startswith("/deliveries/"):
                seen.append(path.split("/")[-1])
            return response

        adapter.client._request = request
        await peer.emit()
        result = await finished(adapter)
        assert result["state"] == "completed" and len(peer.sends) == 1
        assert seen == [result["reply"]] * 2


@pytest.mark.parametrize("limit", [1, 2])
async def test_bounded_and_serial_even_after_cancellation(tmp_path, unused_tcp_port_factory, limit):
    async with connected(tmp_path, unused_tcp_port_factory, concurrency=limit) as (adapter, core, peer):
        entered = []
        release = asyncio.Event()
        real = adapter.handle

        async def handle(event):
            entered.append(event)
            await release.wait()
            await real(event)

        adapter.handle = handle
        await peer.emit("first")
        await until(lambda: len(entered) == 1)
        await adapter.client.cancel(entered[0]["task_id"])
        await peer.emit("same")
        await peer.emit("other", user=20002)
        await until(
            lambda: (
                core.queue.db.execute("SELECT count(*) FROM tasks WHERE state='dispatched'").fetchone()[0]
                == 2
            )
        )
        if limit == 2:
            await until(lambda: len(entered) == 2)
            assert entered[1]["message"]["text"] == "other"
        assert len(entered) == limit
        release.set()
        await until(lambda: len(entered) == 3)
        assert [e["message"]["text"] for e in entered if e["message"]["user_id"] == "20001"] == [
            "first",
            "same",
        ]


async def test_stop_while_waiting_quarantines_chat(tmp_path, unused_tcp_port_factory):
    pending = asyncio.Event()
    async with connected(tmp_path, unused_tcp_port_factory) as (adapter, core, peer):

        async def wait(chat, request):
            pending.set()
            await asyncio.Future()

        adapter.cli.wait = wait
        await peer.emit()
        await asyncio.wait_for(pending.wait(), 5)
    with OrcaStore(adapter.config.state_path) as store:
        row = store.db.execute("SELECT * FROM jobs").fetchone()
        assert row["host"] == row["state"] == "uncertain"
        assert store.blocked("desk", "demo-private", row["session"])
        assert not peer.sends


async def test_cli_redacts_error_and_reaps_process(tmp_path, monkeypatch):
    cli = OrcaCLI(OrcaConfig.from_mapping(settings(tmp_path)))
    failure = {"id": "sim", "ok": False, "error": {"message": "private", "data": {"operationId": "lost-op"}}}
    cli._command = (sys.executable, "-I", "-B", "-c", f"print({json.dumps(failure)!r})")
    with pytest.raises(OrcaError) as error:
        await cli.launch("demo")
    assert "private" not in str(error.value) and error.value.operation == "lost-op"
    original = asyncio.create_subprocess_exec
    created = asyncio.Event()
    children = []

    async def spawn(*args, **kwargs):
        children.append(await original(*args, **kwargs))
        created.set()
        return children[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    cli._command = (sys.executable, "-I", "-B", "-c", "import time;time.sleep(60)")
    task = asyncio.create_task(cli.workspace("demo"))
    await asyncio.wait_for(created.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert children[0].returncode is not None


async def test_group_end_to_end_with_explicit_low_privilege_bot(tmp_path, unused_tcp_port_factory):
    def gateway_edit(raw):
        raw["routes"][0].update(chat_type="group", group="30001", mention="10001")
        raw["apps"][0]["visible_fields"] += ["chat_id", "mentioned_bots"]

    route = settings(tmp_path)["routes"][0] | {"chat_type": "group", "group": "30001"}
    async with connected(
        tmp_path,
        unused_tcp_port_factory,
        gateway_edit=gateway_edit,
        bots={"demo-private": "dedicated_low_privilege"},
        routes=[route],
    ) as (adapter, core, peer):
        await peer.emit("unlisted", group=True, user=20002)
        await peer.emit("hello", group=True)
        job = await finished(adapter)
        assert job["state"] == "completed"
        assert adapter.cli.state["calls"].count("agent send") == 1
        assert len(peer.sends) == 1 and peer.sends[0][1] == "send_group_msg"
        assert peer.sends[0][2]["group_id"] == 30001


async def test_restart_revalidates_persisted_chat(tmp_path, unused_tcp_port_factory):
    async with connected(tmp_path, unused_tcp_port_factory) as (adapter, core, peer):
        await peer.emit("first session")
        first = await finished(adapter)
        assert first["state"] == "completed"
        state = adapter.cli.state

    def moved(command, result):
        if command == "agent show":
            result["places"][0]["hostId"] = "other"

    async with connected(tmp_path, unused_tcp_port_factory, edit=moved) as (adapter, core, peer):
        adapter.cli.state = state
        await peer.emit("second session")
        second = await finished(adapter, 2)
        assert second["state"] == "uncertain" and not peer.sends
        assert first["session"] == second["session"]
        assert state["calls"].count("agent launch") == state["calls"].count("agent send") == 1


async def test_v14323_seven_envelope_contract_and_chinese_pinned_bot(tmp_path):
    """Equivalent in-repo regression for upstream v1.4.323 synthetic envelopes and pinned Chinese bots."""
    from unittest.mock import AsyncMock

    bot_name = "本地助手"
    bot_id = "bot-cn-01"
    sid = "cccccccc-aaaa-bbbb-cccc-000000000007"
    req = "11111111-aaaa-bbbb-cccc-000000000008"
    wid = "work::C:/fake/bot"
    addr = "orca_session_id:" + sid

    raw = settings(
        tmp_path,
        bots={bot_name: {"policy": "private", "id": bot_id}},
        routes=[
            {
                "project": "demo",
                "role": "assistant",
                "chat_type": "private",
                "users": ["20001"],
                "bot": bot_name,
            }
        ],
    )
    cfg = OrcaConfig.from_mapping(raw)
    assert cfg.bot_ids[bot_name] == bot_id
    cli = OrcaCLI(cfg)

    envelopes = {
        "workspace": {
            "bots": [
                {
                    "id": bot_id,
                    "name": bot_name,
                    "agent": "codex",
                    "paused": False,
                    "specialty": None,
                    "linked": [],
                }
            ]
        },
        "ps": {
            "worktrees": [
                {
                    "path": "C:/fake/bot",
                    "botHome": True,
                    "bot": bot_name,
                    "botId": bot_id,
                    "hostId": "local",
                    "worktreeId": wid,
                }
            ],
            "truncated": False,
        },
        "chats": {
            "bot": bot_name,
            "chats": [
                {
                    "id": sid,
                    "home": False,
                    "self": False,
                    "closed": False,
                    "lastActivityAt": 1,
                    "title": None,
                    "lastAsked": None,
                    "lastSaid": None,
                }
            ],
        },
        "launch": {"worktreeId": wid, "outcome": {"kind": "structured", "sessionId": sid}},
        "show": {
            "kind": "chat",
            "orcaSessionId": sid,
            "places": [
                {
                    "orcaSessionId": sid,
                    "kind": "chat",
                    "hostId": "local",
                    "agent": "codex",
                    "worktreeId": wid,
                    "state": "done",
                    "workspace": "test",
                    "title": None,
                    "lastAssistantMessage": None,
                    "paneKey": "wk",
                    "updatedAt": 1,
                }
            ],
        },
        "send": {
            "status": "accepted",
            "receipt": {
                "kind": "chat",
                "v": 1,
                "delivery": "admitted_submitted",
                "orcaSessionId": sid,
                "requestId": req,
                "chat": {
                    "sessionId": sid,
                    "operationId": "synthetic-01",
                    "fingerprint": "demo",
                    "fence": 1,
                    "epoch": "mock",
                },
            },
        },
        "waiting": {"status": "timed_out", "stage": "turn_running", "requestId": req},
        "wait": {
            "status": "done",
            "turn": "own",
            "outcome": "success",
            "orcaSessionId": sid,
            "requestId": req,
        },
    }

    cli._call = AsyncMock(side_effect=[(0, envelopes["workspace"]), (0, envelopes["ps"])])
    assert await cli.workspace(bot_name) == wid

    cli._call = AsyncMock(side_effect=[(0, envelopes["chats"])])
    assert addr in await cli.chats(bot_name)

    cli._call = AsyncMock(side_effect=[(0, envelopes["launch"])])
    assert await cli.launch(wid) == addr

    cli._call = AsyncMock(side_effect=[(0, envelopes["chats"]), (0, envelopes["show"])])
    await cli.verify(bot_name, wid, addr)

    cli._call = AsyncMock(side_effect=[(0, envelopes["send"])])
    sent_req, _, _ = await cli.send(addr, "one")
    assert sent_req == req

    cli._call = AsyncMock(side_effect=[(2, envelopes["waiting"])])
    assert await cli.wait(addr, req) is False

    cli._call = AsyncMock(side_effect=[(0, envelopes["wait"])])
    assert await cli.wait(addr, req) is True

    # Pinned bot ID mismatch must fail closed even when the Chinese name matches.
    mismatched_roster = {"bots": [{**envelopes["workspace"]["bots"][0], "id": "bot-other"}]}
    cli._call = AsyncMock(side_effect=[(0, mismatched_roster), (0, envelopes["ps"])])
    with pytest.raises(OrcaError):
        await cli.workspace(bot_name)

    # Leading-dash or control-char bot names are rejected at config validation.
    for bad_name in ("-evil", "bot/sub", "bot\nname", " "):
        bad_raw = settings(
            tmp_path,
            bots={bad_name: "private"},
            routes=[
                {
                    "project": "demo",
                    "role": "assistant",
                    "chat_type": "private",
                    "users": ["20001"],
                    "bot": bad_name,
                }
            ],
        )
        with pytest.raises(ValueError):
            OrcaConfig.from_mapping(bad_raw)


async def test_l3_run_cancels_overflow_event_when_active_reaches_32(tmp_path):
    cfg = OrcaConfig.from_mapping(settings(tmp_path, concurrency=1))
    cancelled: list[str] = []
    block = asyncio.Event()
    overflow_done = asyncio.Event()

    class OverflowClient:
        async def capabilities(self):
            return {
                "app": "desk",
                "permissions": ["subscribe", "reply", "report"],
                "visible_fields": ["text", "user_id", "chat_type"],
            }

        @asynccontextmanager
        async def events(self):
            async def gen():
                for idx in range(33):
                    yield {
                        "event_id": f"ev-{idx}",
                        "task_id": f"ev-{idx}",
                        "session_id": f"sess-{idx}",
                        "expires_at": 1999999999,
                        "project": "demo",
                        "role": "assistant",
                        "message": {"text": "hi", "user_id": "20001", "chat_type": "private"},
                    }

            yield gen()

        async def cancel(self, event_id):
            cancelled.append(event_id)
            overflow_done.set()
            return {"task_id": event_id, "event_id": event_id, "status": "cancelled"}

    with OrcaStore(cfg.state_path) as store:
        adapter = Adapter(cfg, OverflowClient(), store, Fake(cfg))

        async def slow_handle(_event):
            await block.wait()

        adapter.handle = slow_handle
        run_task = asyncio.create_task(adapter.run())
        try:
            await asyncio.wait_for(overflow_done.wait(), timeout=5)
            assert cancelled == ["ev-32"]
        finally:
            block.set()
            run_task.cancel()
            with suppress(asyncio.CancelledError):
                await run_task


@pytest.mark.parametrize("bad_top", [{"hostId": "remote"}, {"isLocal": False}, {"server": "remote-1"}])
async def test_l4_agent_show_checks_top_level_local_when_places_empty(tmp_path, bad_top):
    def edit(command, result):
        if command == "agent show":
            result["places"] = []
            result.update(bad_top)

    cli = Fake(OrcaConfig.from_mapping(settings(tmp_path)), edit)
    workspace = await cli.workspace("demo-private")
    chat = await cli.launch(workspace)
    with pytest.raises(OrcaError):
        await cli.verify("demo-private", workspace, chat)


@pytest.mark.parametrize("bad_id", ["bad id", "-leading-dash", "id\nnewline", " ", ""])
async def test_l4_bot_list_validates_selected_id_identifier(tmp_path, bad_id):
    def edit(command, result):
        if command == "bot list":
            result["bots"][0]["id"] = bad_id

    cli = Fake(OrcaConfig.from_mapping(settings(tmp_path)), edit)
    with pytest.raises(OrcaError):
        await cli.workspace("demo-private")
