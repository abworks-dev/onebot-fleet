"""Narrow-privilege loopback bridge between Gateway v1 and the Alma channel plugin."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import suppress
from pathlib import Path

from aiohttp import web

from .alma_bridge_config import AlmaBridgeConfig
from .alma_bridge_store import AlmaBridgeStore, BridgeConflict
from .gateway_client import GatewayClient, GatewayError
from .gateway_config import fingerprint, strict_json

BASE = "/v1/alma"
MAX_BODY = 32768
_ANCHOR_RE = re.compile(r"obfa_[a-f0-9]{32}")
_HANDOFF_INPUTS = frozenset({"queued", "waiting", "ignored", "busy", "duplicate", "unknown"})


class _Rejected(Exception):
    def __init__(self, status=400, code="invalid_request"):
        self.status = status
        self.code = code


def _valid(condition, status=400, code="invalid_request"):
    if not condition:
        raise _Rejected(status, code)


async def _json_body(request):
    if request.content_type != "application/json":
        raise _Rejected(415, "json_required")
    try:
        async with asyncio.timeout(2):
            raw = (await request.read()).decode("utf-8")
            body = strict_json(raw)
    except TimeoutError:
        raise _Rejected(408, "request_timeout") from None
    except (ValueError, RecursionError):
        raise _Rejected(400, "invalid_json") from None
    _valid(isinstance(body, dict))
    return body


def _chat_id(event, kind):
    msg = event["message"]
    raw = msg["chat_id"] if kind == "group" else msg["user_id"]
    return f"{kind}:{raw}:{event['session_id'][:16]}"


def _plain_reply(value):
    _valid(
        isinstance(value, str)
        and 0 < len(value) <= 4000
        and bool(value.strip())
        and "\x00" not in value
        and "[CQ:" not in value
    )
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise _Rejected(400, "invalid_text") from None
    return value


class AlmaBridge:
    def __init__(self, config: AlmaBridgeConfig, client: GatewayClient, store: AlmaBridgeStore, bridge_token):
        self.config = config
        self.client = client
        self.store = store
        self._token_digest = hashlib.sha256(bridge_token.encode("ascii")).digest()
        self._runner = None
        self._running = False
        self._stream_active = False
        self._stream_task = None
        self._heartbeat_interval = 15.0
        self._disconnect_poll = 0.05
        self._reply_poll_delay = 0.2

    def _app(self):
        app = web.Application(middlewares=[self._guard], client_max_size=MAX_BODY)
        app.router.add_get(BASE + "/capabilities", self._capabilities)
        app.router.add_get(BASE + "/events", self._events)
        app.router.add_post(BASE + "/handoffs", self._handoff)
        app.router.add_post(BASE + "/replies", self._reply)
        return app

    async def start(self):
        if not self.config.enabled:
            raise ValueError("Alma bridge disabled")
        self._running = True
        self._runner = web.AppRunner(self._app(), access_log=None, shutdown_timeout=1)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", self.config.bridge_port).start()

    async def stop(self):
        self._running = False
        if self._stream_task and not self._stream_task.done():
            self._stream_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._stream_task
        self._stream_task = None
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        await self._cleanup_pushed()

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, *_):
        await self.stop()

    @web.middleware
    async def _guard(self, request, handler):
        try:
            auth = request.headers.getall("Authorization", [])
            candidate = b""
            if len(auth) == 1 and auth[0].startswith("Bearer ") and auth[0].isascii():
                candidate = hashlib.sha256(auth[0][7:].encode("ascii")).digest()
            if not hmac.compare_digest(candidate, self._token_digest):
                raise _Rejected(401, "unauthorized")
            if (
                request.headers.getall("Host", [])
                not in ([f"127.0.0.1:{self.config.bridge_port}"], [f"localhost:{self.config.bridge_port}"])
                or "Origin" in request.headers
            ):
                raise _Rejected(403, "forbidden")
            _valid("?" not in request.raw_path and "Content-Encoding" not in request.headers)
            if not self._running:
                raise _Rejected(503, "unavailable")
            return await handler(request)
        except _Rejected as exc:
            return web.json_response({"error": exc.code}, status=exc.status)
        except web.HTTPException as exc:
            return web.json_response({"error": "request_rejected"}, status=exc.status)
        except Exception:
            return web.json_response({"error": "unavailable"}, status=503)

    async def _capabilities(self, _request):
        return web.json_response(
            {
                "version": 1,
                "channel": "onebot-fleet",
                "account": self.config.account,
                "format": "text",
                "attachments": False,
                "proactive": False,
            }
        )

    async def _cleanup_pushed(self):
        for event_id in self.store.interrupt_pushed():
            with suppress(GatewayError, RuntimeError):
                await self.client.cancel(event_id)

    async def _events(self, request):
        if self._stream_active:
            raise _Rejected(409, "already_connected")
        self._stream_active = True
        self._stream_task = asyncio.current_task()
        prepared = False
        response = web.StreamResponse(
            status=200,
            headers={"Content-Type": "application/x-ndjson; charset=utf-8", "Cache-Control": "no-store"},
        )
        try:
            try:
                self.config.check_capabilities(await self.client.capabilities())
            except (GatewayError, ValueError) as exc:
                status = exc.status if isinstance(exc, GatewayError) and exc.status in (401, 403) else 503
                raise _Rejected(status, "gateway_unavailable") from None

            await response.prepare(request)
            prepared = True
            write_lock = asyncio.Lock()

            async def send_frame(payload):
                data = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                async with write_lock:
                    await response.write(data)

            async def heartbeat():
                while self._running:
                    await asyncio.sleep(self._heartbeat_interval)
                    await send_frame({"type": "ping"})

            async def watch_disconnect():
                while self._running:
                    if request.transport is None or request.transport.is_closing():
                        return
                    await asyncio.sleep(self._disconnect_poll)

            async def pump():
                async with self.client.events() as events:
                    async for event in events:
                        if not self._running:
                            break
                        key = event["event_id"]
                        route = self.config.authorize(event)
                        if not route:
                            with suppress(GatewayError):
                                await self.client.cancel(key)
                            continue
                        msg = event["message"]
                        kind = msg["chat_type"]
                        chat_id = _chat_id(event, kind)
                        sender = msg["user_id"]
                        mentioned = bool(msg.get("mentioned_bots")) if kind == "group" else False
                        anchor = "obfa_" + secrets.token_hex(16)
                        if not self.store.claim(
                            self.config.app,
                            event,
                            anchor=anchor,
                            chat_id=chat_id,
                            kind=kind,
                            sender=sender,
                            account=self.config.account,
                        ):
                            continue
                        try:
                            if time.time() >= event["expires_at"]:
                                raise GatewayError()
                            ack = await self.client.ack(key)
                            if ack["status"] != "accepted":
                                raise GatewayError()
                        except GatewayError:
                            self.store.mark_uncertain_event(key)
                            with suppress(GatewayError):
                                await self.client.cancel(key)
                            continue
                        frame = {
                            "type": "message",
                            "anchor": anchor,
                            "chatId": chat_id,
                            "kind": kind,
                            "account": self.config.account,
                            "sender": sender,
                            "text": msg["text"],
                            "mentioned": mentioned,
                            "timestamp": msg.get("timestamp", int(time.time())),
                            "expiresAt": event["expires_at"],
                        }
                        try:
                            await send_frame(frame)
                        except (ConnectionResetError, OSError, RuntimeError):
                            self.store.mark_uncertain_event(key)
                            with suppress(GatewayError):
                                await self.client.cancel(key)
                            raise

            await send_frame({"type": "ready", "account": self.config.account})
            pump_task = asyncio.create_task(pump())
            ping_task = asyncio.create_task(heartbeat())
            disc_task = asyncio.create_task(watch_disconnect())
            try:
                done, pending = await asyncio.wait(
                    {pump_task, ping_task, disc_task}, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for task in done:
                    with suppress(
                        asyncio.CancelledError,
                        ConnectionResetError,
                        OSError,
                        RuntimeError,
                        GatewayError,
                    ):
                        task.result()
            finally:
                for task in (pump_task, ping_task, disc_task):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(pump_task, ping_task, disc_task, return_exceptions=True)
        finally:
            try:
                await self._cleanup_pushed()
                if prepared:
                    with suppress(ConnectionResetError, OSError, RuntimeError):
                        await response.write_eof()
            finally:
                self._stream_active = False
                if self._stream_task is asyncio.current_task():
                    self._stream_task = None
        return response

    async def _handoff(self, request):
        body = await _json_body(request)
        _valid(set(body) == {"anchor", "status"})
        anchor = body["anchor"]
        status = body["status"]
        _valid(isinstance(anchor, str) and _ANCHOR_RE.fullmatch(anchor))
        _valid(isinstance(status, str) and status in _HANDOFF_INPUTS)
        row = self.store.by_anchor(anchor)
        if row is None:
            raise _Rejected(404, "not_found")
        if time.time() >= row["expires"] and row["handoff"] == "pushed" and row["state"] == "active":
            self.store.mark_closed(anchor, "expired")
            with suppress(GatewayError):
                await self.client.cancel(row["event"])
            raise _Rejected(409, "expired")
        try:
            updated = self.store.record_handoff(anchor, status)
        except BridgeConflict:
            raise _Rejected(409, "handoff_conflict") from None
        if updated is None:
            raise _Rejected(404, "not_found")
        event_id = updated["event"]
        if status == "queued":
            try:
                res = await self.client.status(event_id, "running")
                if res["status"] != "running":
                    raise GatewayError(409)
            except GatewayError as exc:
                self.store.mark_closed(anchor, "failed" if exc.status in (403, 409) else "uncertain")
                raise _Rejected(exc.status or 503, "gateway_rejected") from None
        elif status == "waiting":
            try:
                res = await self.client.status(event_id, "waiting_input")
                if res["status"] != "waiting_input":
                    raise GatewayError(409)
            except GatewayError as exc:
                self.store.mark_closed(anchor, "failed" if exc.status in (403, 409) else "uncertain")
                raise _Rejected(exc.status or 503, "gateway_rejected") from None
        elif status == "busy":
            try:
                await self.client.status(event_id, "failed", "alma_busy")
            except GatewayError:
                with suppress(GatewayError):
                    await self.client.cancel(event_id)
        else:
            # ignored, duplicate, unknown: close Gateway reply permission conservatively.
            with suppress(GatewayError):
                await self.client.cancel(event_id)
        return web.json_response({"anchor": anchor, "handoff": updated["handoff"], "state": updated["state"]})

    async def _reply(self, request):
        body = await _json_body(request)
        _valid(set(body) == {"anchor", "chatId", "kind", "account", "text"})
        anchor = body["anchor"]
        chat_id = body["chatId"]
        kind = body["kind"]
        account = body["account"]
        _valid(isinstance(anchor, str) and _ANCHOR_RE.fullmatch(anchor))
        _valid(isinstance(chat_id, str) and bool(chat_id))
        _valid(kind in ("private", "group"))
        _valid(isinstance(account, str) and bool(account))
        text = _plain_reply(body["text"])

        row = self.store.by_anchor(anchor)
        if row is None:
            raise _Rejected(404, "not_found")
        if row["chat_id"] != chat_id or row["kind"] != kind or row["account"] != account:
            raise _Rejected(403, "anchor_mismatch")

        digest = fingerprint(text)
        if row["delivery"] != "idle":
            if row["reply_digest"] != digest:
                raise _Rejected(409, "reply_conflict")
            if row["delivery"] == "sent" and row["message_id"]:
                return web.json_response({"anchor": anchor, "status": "sent", "messageId": row["message_id"]})
            return web.json_response(
                {"anchor": anchor, "status": row["delivery"], "messageId": None}, status=409
            )

        if row["handoff"] not in ("queued", "waiting") or row["state"] not in ("handed_off", "waiting"):
            raise _Rejected(409, "not_replyable")
        if time.time() >= row["expires"]:
            self.store.mark_closed(anchor, "expired")
            with suppress(GatewayError):
                await self.client.cancel(row["event"])
            raise _Rejected(409, "expired")

        event_id = row["event"]
        try:
            task = await self.client.task(event_id)
            if (
                task["status"] not in ("accepted", "running", "waiting_input")
                or task.get("expires_at") != row["expires"]
                or time.time() >= row["expires"]
            ):
                self.store.mark_closed(anchor, "failed")
                raise _Rejected(409, "task_inactive")
            recheck = await self.client.status(event_id, "running")
            if recheck["status"] != "running" or time.time() >= row["expires"]:
                self.store.mark_closed(anchor, "failed")
                raise _Rejected(409, "task_inactive")
        except GatewayError as exc:
            self.store.mark_closed(anchor, "failed" if exc.status in (403, 409) else "uncertain")
            raise _Rejected(exc.status or 503, "gateway_rejected") from None

        try:
            claimed = self.store.begin_delivery(anchor, digest)
        except BridgeConflict:
            raise _Rejected(409, "not_replyable") from None
        if claimed is None:
            raise _Rejected(404, "not_found")

        reply_key = claimed["reply"]
        try:
            receipt = await self.client.reply(event_id, text, key=reply_key)
            for _ in range(3):
                if receipt["status"] not in ("pending", "sending"):
                    break
                await asyncio.sleep(self._reply_poll_delay)
                receipt = await self.client.delivery(event_id, key=reply_key)
        except asyncio.CancelledError:
            self.store.finish_delivery(anchor, "uncertain", None)
            raise
        except GatewayError as exc:
            if exc.status in (400, 403, 409):
                # Never treat a 400/403/409 conflict as 200 sent; only proven 404 absence is failed.
                try:
                    await self.client.delivery(event_id, key=reply_key)
                except asyncio.CancelledError:
                    self.store.finish_delivery(anchor, "uncertain", None)
                    raise
                except GatewayError as check_exc:
                    if check_exc.status == 404:
                        self.store.finish_delivery(anchor, "failed", None)
                        raise _Rejected(exc.status, "gateway_rejected") from None
                self.store.finish_delivery(anchor, "uncertain", None)
                return web.json_response(
                    {"anchor": anchor, "status": "uncertain", "messageId": None}, status=502
                )
            self.store.finish_delivery(anchor, "uncertain", None)
            return web.json_response({"anchor": anchor, "status": "uncertain", "messageId": None}, status=502)

        state = receipt["status"]
        if state == "sent":
            message_id = receipt["message_id"]
            self.store.finish_delivery(anchor, "sent", message_id)
            with suppress(GatewayError):
                await self.client.status(event_id, "completed", "alma_replied_onebot_ack")
            return web.json_response({"anchor": anchor, "status": "sent", "messageId": message_id})
        if state == "failed":
            self.store.finish_delivery(anchor, "failed", None)
            with suppress(GatewayError):
                await self.client.status(event_id, "failed", "onebot_send_failed")
            return web.json_response({"anchor": anchor, "status": "failed", "messageId": None}, status=502)
        self.store.finish_delivery(anchor, "uncertain", None)
        return web.json_response({"anchor": anchor, "status": "uncertain", "messageId": None}, status=502)


async def serve(config: AlmaBridgeConfig, client: GatewayClient, bridge_token: str):
    if not config.enabled:
        raise ValueError("Alma bridge disabled")
    with AlmaBridgeStore(config.state_path) as store:
        async with client, AlmaBridge(config, client, store, bridge_token):
            print(json.dumps({"alma_bridge": "listening", "port": config.bridge_port}), flush=True)
            while True:
                await asyncio.sleep(1)


def configure(parser):
    sub = parser.add_subparsers(dest="alma_command", required=True)
    for command in ("validate", "serve"):
        sub.add_parser(command).add_argument("--config", required=True, type=Path)


def run(args, parser):
    try:
        config = AlmaBridgeConfig.load(args.config)
        client = GatewayClient(config.gateway_port, config.gateway_token_env, os.environ)
        bridge_token = config.bridge_token(os.environ)
        if args.alma_command == "validate":
            print(json.dumps({"valid": True, "enabled": config.enabled, "routes": len(config.routes)}))
            return
        asyncio.run(serve(config, client, bridge_token))
    except KeyboardInterrupt:
        return
    except (ValueError, RuntimeError, OSError, sqlite3.Error, ExceptionGroup):
        parser.error("Alma bridge unavailable: check enabled policy, credentials, state lock and local ports")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    configure(parser)
    run(parser.parse_args(), parser)


if __name__ == "__main__":
    main()
