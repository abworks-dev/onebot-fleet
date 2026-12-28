"""Real loopback OneBot peers and independently authenticated v1 clients."""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

from onebot_fleet.core import FleetCore
from onebot_fleet.gateway import GatewayCore
from onebot_fleet.gateway_config import GatewayConfig
from onebot_fleet.gateway_store import GatewayStore

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "gateway.json"
ENV = {f"DEMO_{name}": name * 12 for name in ("PRIMARY", "BACKUP", "DESK", "TEAM", "NOTIFY")}


async def until(predicate):
    async with asyncio.timeout(6):
        while not predicate():
            await asyncio.sleep(0.02)


class Peer:
    def __init__(self):
        self.ws = {}
        self.sends = []
        self.members = []
        self.mode = "ack"
        self.member_gate = asyncio.Event()
        self.member_gate.set()

    async def handler(self, request):
        bot = request.match_info["bot"]
        key = "DEMO_PRIMARY" if bot == "10001" else "DEMO_BACKUP"
        assert request.headers["Authorization"] == "Bearer " + ENV[key]
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.ws[bot] = ws
        async for msg in ws:
            call = msg.json()
            action = call["action"]
            code = 0
            if action == "get_login_info":
                data = {"user_id": int(bot)}
            elif action == "get_status":
                data = {"online": True, "good": True}
            elif action == "get_group_member_info":
                self.members.append((bot, call["params"]))
                await self.member_gate.wait()
                data = {"user_id": int(bot)}
            else:
                assert action in {"send_group_msg", "send_private_msg"}
                self.sends.append((bot, action, call["params"]))
                if self.mode == "drop":
                    await ws.close()
                    break
                code = 1 if self.mode == "reject" else 0
                data = {"message_id": len(self.sends)}
            await ws.send_json({"echo": call["echo"], "retcode": code, "status": "ok", "data": data})
        return ws

    async def emit(self, text="hello", *, bot="10001", group=False, user=20001, at=True):
        segments = [{"type": "text", "data": {"text": text}}]
        if group and at:
            segments.insert(0, {"type": "at", "data": {"qq": "10001"}})
        await self.ws[bot].send_json(
            {
                "post_type": "message",
                "user_id": user,
                "self_id": int(bot),
                "time": 12345,
                "message_id": int(bot) + 9,
                "message": segments,
                "message_type": "group" if group else "private",
                "group_id": 30001,
            }
        )


class Client:
    def __init__(self, session, port, app):
        self.http = session
        self.url = f"http://127.0.0.1:{port}/v1"
        self.headers = {"Authorization": "Bearer " + ENV["DEMO_" + app]}

    async def open(self):
        self.ws = await self.http.ws_connect(self.url + "/gateway/events", headers=self.headers)
        return self

    async def event(self, ack=True):
        event = await self.ws.receive_json(timeout=4)
        assert event["type"] == "message" and event["version"] == 1
        assert event["event_id"] == event["task_id"]
        if ack:
            await self.ws.send_json({"type": "ack", "task_id": event["task_id"]})
            assert (await self.ws.receive_json(timeout=3))["status"] == "accepted"
        return event

    async def api(self, path, body=None, status=200):
        async with self.http.request(
            "GET" if body is None else "POST", self.url + path, json=body, headers=self.headers
        ) as response:
            data = await response.json()
            assert response.status == status, data
            return data

    async def reply(self, event, text="answer", key="r1", status=200):
        return await self.api(
            "/gateway/replies", {"event_id": event["event_id"], "reply_id": key, "text": text}, status
        )


@asynccontextmanager
async def peer_pool(path, ports, edit=None):
    peer = Peer()
    app = web.Application()
    app.router.add_get("/{bot}", peer.handler)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    onebot = ports()
    await web.TCPSite(runner, "127.0.0.1", onebot).start()
    raw = json.loads(EXAMPLE.read_text(encoding="utf8"))
    raw["port"] = ports()
    raw["fleet"]["state_path"] = str(path / "state.sqlite3")
    raw["fleet"]["budget"] = {"min_interval_seconds": 1, "target_interval_seconds": 1}
    for bot in raw["fleet"]["accounts"]:
        bot["ws_url"] = f"ws://127.0.0.1:{onebot}/" + bot["id"]
    if edit:
        edit(raw)
    try:
        yield peer, GatewayConfig.from_mapping(raw)
    finally:
        peer.member_gate.set()
        await runner.cleanup()


@asynccontextmanager
async def running(path, ports, edit=None):
    async with peer_pool(path, ports, edit) as (peer, config):
        core = GatewayCore(config, ENV)
        try:
            await core.connect()
            await until(lambda: all(c.healthy for c in core._connections.values()))
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6)) as http:
                clients = [Client(http, config.port, a) for a in ("DESK", "TEAM", "NOTIFY")]
                yield core, peer, *clients
        finally:
            peer.member_gate.set()
            await core.disconnect()


async def test_two_clients_dedup_isolation_ack_and_private_affinity(tmp_path, unused_tcp_port_factory):
    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, desk, team, notify):
        await desk.open()
        await team.open()
        await peer.emit(bot="10002")
        event = await desk.event(ack=False)
        assert event["message"] == {"text": "hello", "user_id": "20001", "chat_type": "private"}
        path = "/gateway/tasks/" + event["task_id"]
        await desk.reply(event, status=409)
        await team.api(path, status=404)
        await team.api(path + "/ack", {}, 404)
        await team.reply(event, status=404)
        assert (await desk.api(path + "/ack", {}))["status"] == "accepted"
        for state in ("running", "waiting_input", "running"):
            assert (await desk.api(path + "/status", {"status": state}))["status"] == state
        await peer.emit("/help me", group=True)
        await peer.emit("/help me", group=True, bot="10002")
        group = await team.event()
        assert group["message"] == {"text": "/help me", "chat_type": "group"}
        assert group["session_id"] != event["session_id"]
        await desk.api(
            "/gateway/replies",
            {"event_id": event["event_id"], "reply_id": "r1", "text": "ok", "target": "other"},
            400,
        )
        await desk.reply(event, text=[{"type": "image"}], status=400)
        receipt = await desk.reply(event)
        assert receipt["status"] == "sent" and receipt["message_id"] == "1"
        assert await desk.reply(event) == receipt
        assert await desk.api("/gateway/deliveries/r1") == receipt
        await team.api("/gateway/deliveries/r1", status=404)
        await desk.reply(event, text="changed", status=409)
        await desk.reply(event, key="r2", text="another", status=409)
        assert peer.sends == [
            (
                "10002",
                "send_private_msg",
                {"user_id": 20001, "message": [{"type": "text", "data": {"text": "answer"}}]},
            )
        ]
        await desk.api(path + "/status", {"status": "completed", "result": "done"})
        assert (await desk.api(path))["result"] == "done"
        assert sum(core._store.status()["inbound"].values()) == 2
        assert (await team.api("/gateway/tasks/" + group["task_id"] + "/cancel", {}))["status"] == "cancelled"
        await team.reply(group, status=409)
        await desk.api("/publications", {}, 403)
        await notify.api(path, status=403)


async def test_gateway_auth_and_publisher(tmp_path, unused_tcp_port_factory):
    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, desk, team, notify):
        caps = await desk.api("/gateway/capabilities")
        assert caps["app"] == "desk" and "notify" not in caps["permissions"]
        for headers, path, status in [
            ({}, "/unknown", 401),
            ({"Authorization": "Bearer invalid"}, "/gateway/events", 401),
            (list(desk.headers.items()) * 2, "/gateway/events", 401),
            ({**desk.headers, "Host": "example.invalid"}, "/gateway/events", 403),
            ({**desk.headers, "Origin": "null"}, "/gateway/events", 403),
            (desk.headers, "/gateway/events?token=x", 400),
            (desk.headers, "/unknown", 404),
        ]:
            async with desk.http.get(desk.url + path, headers=headers) as res:
                assert res.status == status
                assert ENV["DEMO_DESK"] not in await res.text()
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await notify.open()
        await desk.open()
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await desk.open()
        msg = {"publication_id": "p1", "target": "standup", "text": "update"}
        await notify.api("/publications", dict(msg, target="private"), 403)
        await notify.api("/publications", dict(msg, text={}), 400)
        assert (await notify.api("/publications", msg, 202))["status"] == "pending"
        await until(lambda: peer.sends)
        async with asyncio.timeout(5):
            while (await notify.api("/publications/p1"))["status"] != "sent":
                await asyncio.sleep(0.05)
        receipt = await notify.api("/publications", msg, 202)
        assert receipt["message_id"] == "1" and receipt["account"] is None
        await notify.api("/publications", dict(msg, text="changed"), 409)
        assert (await notify.api("/status"))["counts"]["sent"] == 1
        assert len(peer.sends) == 1 and peer.members[0][0] == "10001"


async def test_group_failover_but_private_never_switches(tmp_path, unused_tcp_port_factory):
    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, desk, team, _):
        await desk.open()
        await team.open()
        await peer.emit()
        event = await desk.event()
        await core._connections["10001"].stop()
        assert (await desk.reply(event))["status"] == "failed"
        assert not peer.sends
        await peer.emit("/help standby", group=True, bot="10002")
        group = await team.event()
        assert (await team.reply(group))["status"] == "sent"
        assert peer.members == [("10002", {"group_id": 30001, "user_id": 10002, "no_cache": True})]
        assert len(peer.sends) == 1 and peer.sends[0][:2] == ("10002", "send_group_msg")


@pytest.mark.parametrize("block", ["revision", "target"])
async def test_private_choice_rechecks_receiver(tmp_path, unused_tcp_port_factory, monkeypatch, block):
    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, desk, _, _):
        await desk.open()
        await peer.emit(bot="10002")
        event = await desk.event()
        # Exercise selection in isolation. FleetCore.send has its own later safeguards.
        monkeypatch.setitem(core._replies, asyncio.current_task(), ("desk", event["task_id"], "r1"))
        if block == "revision":
            current = core._current

            def revoke_after_resolution(row):
                resolved = current(row)
                assert resolved is not None
                core._admission.change("10002", "pause", "test")
                core._admission.change("10002", "allow", "test")
                return resolved

            monkeypatch.setattr(core, "_current", revoke_after_resolution)
        else:
            operational = core._operational

            def target_held(account, address=None):
                return address != "obf:demo:private:20001" and operational(account, address)

            monkeypatch.setattr(core, "_operational", target_held)
        assert await core._choose("private", "20001") is None
        assert not peer.sends


@pytest.mark.parametrize(("mode", "expected"), [("drop", "uncertain"), ("reject", "failed")])
async def test_wire_failure_latches_and_survives_restart(tmp_path, unused_tcp_port_factory, mode, expected):
    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, desk, team, _):
        await desk.open()
        await peer.emit()
        event = await desk.event()
        peer.mode = mode
        delivery = await desk.reply(event)
        assert delivery["status"] == expected and len(peer.sends) == 1
        await desk.reply(event, key="retry", text="new", status=409)
    async with running(tmp_path, unused_tcp_port_factory) as (_, peer, desk, team, _):
        assert await desk.reply(event) == delivery
        await desk.reply(event, text="different", status=409)
        assert not peer.sends


async def test_revocation_during_member_preflight(tmp_path, unused_tcp_port_factory):
    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, desk, team, _):
        await team.open()
        await peer.emit("/help", group=True, bot="10002")
        event = await team.event()
        peer.member_gate.clear()
        request = asyncio.create_task(team.reply(event))
        await until(lambda: peer.members)
        assert (await team.reply(event))["status"] == "sending"
        await team.reply(event, text="changed", status=409)
        await team.api("/gateway/tasks/" + event["task_id"] + "/cancel", {}, 409)
        core._admission.change("10002", "pause", "test")
        core._admission.change("10002", "allow", "test")
        try:
            conflict = await team.reply(event, key="r2", text="another", status=409)
            assert conflict["error"] == "delivery_in_progress"
            assert (await team.api("/gateway/tasks/" + event["task_id"]))["status"] == "accepted"
        finally:
            peer.member_gate.set()
        assert (await request)["status"] == "failed"
        assert (await team.api("/gateway/tasks/" + event["task_id"]))["status"] == "failed"
        assert peer.sends == []


async def test_revoked_idle_reply_wakes_dispatch(tmp_path, unused_tcp_port_factory, monkeypatch):
    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, desk, *_):
        await desk.open()
        await peer.emit()
        event = await desk.event()
        core._admission.change("10001", "pause", "test")
        wake = asyncio.Event()
        monkeypatch.setitem(core._wake, "desk", wake)
        await desk.reply(event, status=403)
        assert wake.is_set()
        assert (await desk.api("/gateway/tasks/" + event["task_id"]))["status"] == "denied"
        assert peer.sends == []


async def test_slow_app_does_not_block_other_ingress_or_replies(tmp_path, unused_tcp_port_factory):
    def single_slot(raw):
        raw["apps"][0]["concurrency"] = 1

    async with running(tmp_path, unused_tcp_port_factory, single_slot) as (core, peer, desk, team, _):
        await desk.open()
        await team.open()
        await peer.emit("unacked")
        slow = await desk.event(ack=False)
        await peer.emit("backlog", user=20002)
        await peer.emit("/help urgent", group=True)
        fast = await team.event()
        assert fast["message"]["text"] == "/help urgent"
        assert (await team.reply(fast))["status"] == "sent"
        await team.api("/gateway/tasks/" + fast["task_id"] + "/status", {"status": "completed"})
        assert GatewayStore.status(core.config.queue_path)["tasks"] == {
            "dispatched": 1,
            "queued": 1,
            "completed": 1,
        }
        assert len(peer.sends) == 1 and peer.sends[0][1] == "send_group_msg"
        path = "/gateway/tasks/" + slow["task_id"]
        await desk.api(path + "/ack", {})
        await desk.api(path + "/status", {"status": "completed"})
        assert (await desk.event())["message"]["text"] == "backlog"


async def test_order_concurrency_overload_disconnect_and_recovery(tmp_path, unused_tcp_port_factory):
    def limit(raw):
        raw["apps"][0]["queue_limit"] = 2

    async with running(tmp_path, unused_tcp_port_factory, limit) as (core, peer, desk, team, _):
        await desk.open()
        await peer.emit("first")
        first = await desk.event()
        await peer.emit("second")
        await peer.emit("parallel", user=20002)
        parallel = await desk.event(ack=False)
        assert parallel["message"]["text"] == "parallel"
        await peer.emit("third")
        await peer.emit("overload")
        await until(lambda: GatewayStore.status(core.config.queue_path)["tasks"].get("denied") == 1)
        assert (
            core.queue.db.execute("SELECT reason FROM tasks WHERE state='denied'").fetchone()[0]
            == "queue_full"
        )
        await desk.ws.close()
        await until(lambda: core.queue.task("desk", parallel["task_id"])["state"] == "uncertain")
        assert core.queue.task("desk", first["task_id"])["state"] == "accepted"
    async with running(tmp_path, unused_tcp_port_factory, limit) as (core, peer, desk, team, _):
        assert GatewayStore.status(core.config.queue_path)["tasks"] == {
            "uncertain": 2,
            "queued": 2,
            "denied": 1,
        }
        await desk.open()
        second = await desk.event()
        assert second["message"]["text"] == "second" and second["session_id"] == first["session_id"]
        await desk.api("/gateway/tasks/" + second["task_id"] + "/cancel", {})
        assert (await desk.event())["message"]["text"] == "third"
        await desk.reply(first, status=409)


async def test_existing_embedded_ledger_upgrade_and_rollback(tmp_path, unused_tcp_port_factory):
    received = asyncio.Queue()
    async with peer_pool(tmp_path, unused_tcp_port_factory) as (peer, config):
        legacy = FleetCore(
            config.fleet, state_path=config.fleet.state_path, secrets=ENV, message_handler=received.put
        )
        try:
            await legacy.connect()
            await until(lambda: all(c.healthy for c in legacy._connections.values()))
            legacy._admission.change("10001", "pause", "test")
            await peer.emit("embedded", bot="10002")
            original = (await asyncio.wait_for(received.get(), timeout=4)).dedup_key
            address = "obf:demo:private:20001"
            assert (await legacy.send(address, "old reply", reply_to=original)).success
            key = legacy._delivery_key(original, address, "old reply", original)
            historical = legacy._store.outbound(key)
            paused = legacy._admission.snapshot("10001")
            budget = legacy._budget.status()
            assert historical["state"] == "sent" and historical["account"] == "10002"
            assert budget["reservations_total"] == 1
        finally:
            await legacy.disconnect()
        assert not config.queue_path.exists()

    def check_history(owner):
        assert owner._store.inbound(original)["state"] == "handed_off"
        assert owner._store.outbound(key) == historical
        assert owner._admission.snapshot("10001") == paused
        assert owner._budget.status()["reservations_total"] == 1
        assert owner._budget.status()["last_reserved_at"] == budget["last_reserved_at"]

    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, desk, _, _):
        check_history(core)
        await desk.open()
        await peer.emit("embedded", bot="10002")
        await peer.emit("gateway", bot="10002")
        event = await desk.event()
        assert event["message"]["text"] == "gateway"
        await desk.api("/gateway/tasks/" + event["task_id"] + "/status", {"status": "completed"})
        assert not peer.sends

    async with peer_pool(tmp_path, unused_tcp_port_factory) as (peer, config):
        rollback = FleetCore(config.fleet, state_path=config.fleet.state_path, secrets=ENV)
        try:
            await rollback.connect()
            await until(lambda: all(c.healthy for c in rollback._connections.values()))
            check_history(rollback)
            assert rollback._store.status()["inbound"] == {"handed_off": 2}
            replay = await rollback.send(address, "old reply", reply_to=original)
            assert replay.success and replay.message_id == historical["message_id"]
            assert not peer.sends
            assert GatewayStore.status(config.queue_path)["tasks"] == {"completed": 1}
        finally:
            await rollback.disconnect()


async def test_queued_route_change_and_old_owner_rollback(tmp_path, unused_tcp_port_factory):
    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, desk, team, _):
        await peer.emit("queued")
        await until(lambda: GatewayStore.status(core.config.queue_path)["tasks"].get("queued"))
        with pytest.raises((RuntimeError, OSError)):
            await GatewayCore(core.config, ENV).connect()
        await desk.open()
        event = await desk.event()
        assert (await desk.reply(event))["status"] == "sent"
        await peer.emit("stale")
        await until(lambda: GatewayStore.status(core.config.queue_path)["tasks"].get("queued"))
        before = core._budget.status()

    def reroute(raw):
        raw["routes"][0]["role"] = "changed"

    async with running(tmp_path, unused_tcp_port_factory, reroute) as (core, peer, desk, team, _):
        await desk.open()
        await until(lambda: GatewayStore.status(core.config.queue_path)["tasks"].get("denied"))
        assert peer.sends == []
        await core.disconnect()
        legacy = FleetCore(core.settings, state_path=core.config.fleet.state_path, secrets=ENV)
        try:
            await legacy.connect()
            assert legacy._store.status()["outbound"] == {"sent": 1}
            after = legacy._budget.status()
            assert after["reservations_total"] == before["reservations_total"] == 1
            assert after["last_reserved_at"] == before["last_reserved_at"]
        finally:
            await legacy.disconnect()


@pytest.mark.parametrize("action", ["ws", "ack", "running", "completed", "cancel"])
async def test_duplicate_requires_current_admission(tmp_path, unused_tcp_port_factory, action):
    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, desk, *_):
        await desk.open()
        await peer.emit()
        event = await desk.event()
        path = "/gateway/tasks/" + event["task_id"]
        report = action in ("running", "completed")
        endpoint = path + "/" + ("status" if report else "ack" if action == "ws" else action)
        body = {"status": action} if report else {}
        first = await desk.api(endpoint, body)
        assert await desk.api(endpoint, body) == first
        core._admission.change("10001", "pause", "test")
        core._admission.change("10001", "allow", "test")
        if action == "ws":
            await desk.ws.send_json({"type": "ack", "task_id": event["task_id"]})
            assert await desk.ws.receive_json(timeout=3) == {"type": "error", "error": "inactive"}
        else:
            await desk.api(endpoint, body, 403)
        expected = first["status"] if action in ("completed", "cancel") else "denied"
        assert (await desk.api(path))["status"] == expected


async def test_ws_duplicate_ack_expires_before_maintenance(tmp_path, unused_tcp_port_factory):
    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, desk, *_):
        await desk.open()
        await peer.emit()
        event = await desk.event()
        with core.queue.db as db:
            db.execute("UPDATE tasks SET expires=created WHERE id=?", (event["task_id"],))
        await desk.ws.send_json({"type": "ack", "task_id": event["task_id"]})
        assert await desk.ws.receive_json(timeout=3) == {"type": "error", "error": "invalid_transition"}
        row = core.queue.task("desk", event["task_id"])
        assert (row["state"], row["reason"]) == ("uncertain", "deadline")


async def test_pump_expires_backlog_before_dispatch(tmp_path, unused_tcp_port_factory):
    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, desk, *_):
        await peer.emit("old")
        await until(lambda: core.queue.candidates("desk", 1))
        old = core.queue.candidates("desk", 1)[0]
        with core.queue.db as db:
            db.execute("UPDATE tasks SET expires=created WHERE id=?", (old["id"],))
        await desk.open()
        await peer.emit("fresh")
        assert (await desk.event())["message"]["text"] == "fresh"
        row = core.queue.task("desk", old["id"])
        assert (row["state"], row["reason"]) == ("expired", "deadline")


async def test_ws_serializes_event_and_ack(tmp_path, unused_tcp_port_factory, monkeypatch):
    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, desk, *_):
        await desk.open()
        ws = core._sockets["desk"]
        send = ws.send_json
        release = asyncio.Event()
        calls = []

        async def slow_send(data):
            calls.append(data["type"])
            await send(data)
            if data["type"] == "message":
                await release.wait()

        monkeypatch.setattr(ws, "send_json", slow_send)
        await peer.emit()
        event = await desk.event(ack=False)
        try:
            await desk.ws.send_json({"type": "ack", "task_id": event["task_id"]})
            await until(lambda: core.queue.task("desk", event["task_id"])["state"] == "accepted")
            assert calls == ["message"]
        finally:
            release.set()
        assert (await desk.ws.receive_json(timeout=3))["status"] == "accepted"
        assert calls == ["message", "ack"]


async def test_expiry_denies_reply(tmp_path, unused_tcp_port_factory):
    def brief(raw):
        raw["apps"][0]["reply_ttl"] = 1

    async with running(tmp_path, unused_tcp_port_factory, brief) as (core, peer, desk, team, _):
        await desk.open()
        await peer.emit()
        event = await desk.event()
        await asyncio.sleep(max(0, event["expires_at"] - time.time() + 0.02))
        await desk.reply(event, status=409)
        assert (await desk.api("/gateway/tasks/" + event["task_id"]))["reason"] == "deadline"
        assert peer.sends == []


async def test_subscription_only_and_ambiguous_routes(tmp_path, unused_tcp_port_factory):
    def restricted(raw):
        raw["apps"][0]["permissions"] = ["subscribe"]
        raw["routes"].append(dict(raw["routes"][1], app="desk"))

    async with running(tmp_path, unused_tcp_port_factory, restricted) as (core, peer, desk, team, _):
        await desk.open()
        await team.open()
        await peer.emit("/help invalid", group=True, at=False)
        await peer.emit("/help ambiguous", group=True)
        await peer.emit("/other", group=True)
        await peer.emit("read only")
        event = await desk.event()
        assert event["message"]["text"] == "read only"
        assert GatewayStore.status(core.config.queue_path)["tasks"] == {"denied": 2, "accepted": 1}
        await desk.reply(event, status=403)
        await desk.api("/gateway/tasks/" + event["task_id"] + "/status", {"status": "completed"}, 403)
        assert not peer.sends
