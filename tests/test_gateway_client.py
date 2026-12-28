"""Exercise the public client over real HTTP and WebSocket connections."""

from contextlib import asynccontextmanager

import pytest
from aiohttp import web
from test_gateway_integration import ENV, running

from onebot_fleet.gateway_client import GatewayClient, GatewayError, reply_id


def test_loopback_credentials_and_stable_keys():
    for port in (True, 1, 65536, "127.0.0.1:18792", "18792?key"):
        with pytest.raises(ValueError):
            GatewayClient(port, "DEMO_DESK", ENV)
    for token in (None, "too_short", "bad\n" + "A" * 40, "B" * 513):
        with pytest.raises(ValueError) as err:
            GatewayClient(18792, "APP", {"APP": token})
        assert str(token) not in str(err.value)
    assert reply_id("event") == reply_id("event")
    assert len({reply_id("event"), reply_id("event", "2"), reply_id("other")}) == 3
    assert ENV["DEMO_DESK"] not in repr(GatewayClient(18792, "DEMO_DESK", ENV))


async def test_protocol(tmp_path, unused_tcp_port_factory):
    async with running(tmp_path, unused_tcp_port_factory) as (core, peer, *_):
        async with GatewayClient(core.config.port, "DEMO_DESK", ENV) as client, client.events() as events:
            assert (await client.capabilities())["app"] == "desk"
            await peer.emit()
            event = await anext(events)
            key = event["event_id"]
            assert (await client.ack(key))["status"] == "accepted"
            assert (await client.status(key, "running"))["status"] == "running"
            received = await client.reply(key, "收到")
            assert received == await client.delivery(key) == await client.reply(key, "收到")
            assert received["status"] == "sent" and received["message_id"] == "1"
            assert len(peer.sends) == 1
            with pytest.raises(GatewayError) as err:
                await client.reply(key, "changed")
            assert err.value.status == 409
            await client.status(key, "completed", "confirmed")
            assert (await client.task(key))["result"] == "confirmed"
            await peer.emit("second")
            other = (await anext(events))["task_id"]
            assert (await client.cancel(other))["status"] == "cancelled"
            for unsafe in ("../events", "a?secret", "..", "http://localhost", "x#frag"):
                with pytest.raises(GatewayError):
                    await client.task(unsafe)


@asynccontextmanager
async def server(port, handler):
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
        async with GatewayClient(port, "DEMO_DESK", ENV) as client:
            yield client
    finally:
        await runner.cleanup()


async def test_lost_post_queries_same_id_only(unused_tcp_port):
    calls = []

    async def handle(req):
        assert req.headers.getall("Authorization") == ["Bearer " + ENV["DEMO_DESK"]]
        assert not req.query_string
        assert not {"Origin", "Content-Encoding", "Accept-Encoding", "Sec-WebSocket-Extensions"} & set(
            req.headers
        )
        calls.append(req.path)
        if req.path.endswith("/events"):
            ws = web.WebSocketResponse()
            await ws.prepare(req)
            await ws.send_json({"type": "unexpected"})
            await ws.close()
            return ws
        if req.method == "POST":
            assert await req.json() == {"event_id": "e", "reply_id": reply_id("e"), "text": "ok"}
            req.transport.close()
            return web.Response()
        return web.json_response(
            {"task_id": "e", "reply_id": reply_id("e"), "status": "sent", "message_id": "1"}
        )

    async with server(unused_tcp_port, handle) as client:
        async with client.events() as events:
            with pytest.raises(GatewayError):
                await anext(events)
        assert (await client.reply("e", "ok"))["status"] == "sent"
    assert calls == ["/v1/gateway/events", "/v1/gateway/replies", "/v1/gateway/deliveries/" + reply_id("e")]


async def test_redirects_never_followed(unused_tcp_port):
    calls = []

    async def handle(req):
        calls.append(req.path)
        if req.path == "/other":
            return web.Response(status=500)
        raise web.HTTPFound("/other")

    async with server(unused_tcp_port, handle) as client:
        with pytest.raises(GatewayError):
            await client.capabilities()
        with pytest.raises(GatewayError):
            async with client.events():
                pytest.fail()
    assert calls == ["/v1/gateway/capabilities", "/v1/gateway/events"]


@pytest.mark.parametrize(
    "change",
    [
        {"task_id": "other"},
        {"reply_id": "other"},
        {"message_id": ""},
        {"message_id": True},
        {"status": "bogus"},
    ],
)
async def test_bad_receipts(unused_tcp_port, change):
    async def handle(req):
        return web.json_response(
            {"task_id": "e", "reply_id": reply_id("e"), "status": "sent", "message_id": "1", **change}
        )

    async with server(unused_tcp_port, handle) as client:
        with pytest.raises(GatewayError):
            await client.delivery("e")
