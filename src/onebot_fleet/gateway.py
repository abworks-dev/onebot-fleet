"""Local v1 text gateway. FleetCore is the only owner of OneBot side effects."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
from dataclasses import asdict
from pathlib import Path

from aiohttp import WSMsgType, web

from .core import PUBLICATION, FleetCore, target
from .gateway_config import App, GatewayConfig, fingerprint, strict_json, validate_state_path
from .gateway_store import ACTIVE, DISPATCHED, EXECUTING, GatewayStore, Rejected
from .publisher import Publisher

APP = web.RequestKey("gateway_app", App) if hasattr(web, "RequestKey") else "gateway_app"
BASE = "/v1/gateway"
MAX_BODY = 32768


def _valid(condition):
    if not condition:
        raise Rejected(400, "invalid_request")


def _identifier(value):
    _valid(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", value))
    return value


def _plain(value, maximum):
    _valid(isinstance(value, str) and 0 < len(value) <= maximum and value.strip())
    try:
        value.encode()
    except UnicodeError:
        raise Rejected(400, "invalid_text") from None
    return value


def _require(app, permission):
    if permission not in app.permissions:
        raise Rejected(403, "forbidden")


async def _body(request):
    if request.content_type != "application/json":
        raise Rejected(415, "json_required")
    try:
        async with asyncio.timeout(2):
            body = strict_json((await request.read()).decode("utf-8"))
    except TimeoutError:
        raise Rejected(408, "request_timeout") from None
    except (ValueError, RecursionError):
        raise Rejected(400, "invalid_json") from None
    _valid(isinstance(body, dict))
    return body


def _task_view(row):
    return {
        "task_id": row["id"],
        "event_id": row["id"],
        "status": row["state"],
        "expires_at": row["expires"],
        "reason": row["reason"],
        "result": row["result"],
    }


def _delivery_view(row):
    return {
        "task_id": row["task_id"],
        "reply_id": row["reply_id"],
        "status": row["state"],
        "message_id": row["message_id"],
    }


class GatewayPublisher(Publisher):
    @staticmethod
    def _view(row):
        # Notification clients know aliases only. Preserve the legacy response shape.
        return {**Publisher._view(row), "account": None}


class GatewayCore(FleetCore):
    def __init__(self, config: GatewayConfig, environ):
        secrets = config.credentials(environ)
        super().__init__(
            config.fleet,
            state_path=validate_state_path(config.fleet.state_path),
            secrets={a.token_env: secrets[a.token_env] for a in config.fleet.accounts},
        )
        self.config = config
        self._tokens = {
            key: hashlib.sha256(secrets[a.token_env].encode()).digest() for key, a in config.apps.items()
        }
        self._notifications = GatewayPublisher(
            config.publisher,
            str(self._path) + ".publications.sqlite3",
            {c.token_env: secrets[c.token_env] for c in config.publisher.clients},
            self._publish_once,
        )
        self._runner = None
        self.queue = None
        self._sockets = {}
        self._replies = {}
        self._wake = {app: asyncio.Event() for app in config.apps}

    async def _start_services(self):
        self.queue = GatewayStore(self.config.queue_path)
        app = web.Application(middlewares=[self._guard], client_max_size=MAX_BODY)
        app.router.add_get(BASE + "/capabilities", self._capabilities)
        app.router.add_get(BASE + "/events", self._events)
        app.router.add_get(BASE + "/tasks/{id}", self._task)
        app.router.add_post(BASE + "/tasks/{id}/{action:ack|status|cancel}", self._task)
        app.router.add_post(BASE + "/replies", self._reply)
        app.router.add_get(BASE + "/deliveries/{id}", self._delivery)
        await self._notifications.start(shared_app=app)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", self.config.port).start()
        self._tasks.append(asyncio.create_task(self._maintenance()))

    async def _maintenance(self):
        while True:
            await asyncio.sleep(1)
            self.queue.expire()

    async def _stop(self):
        self._running = False
        try:
            try:
                if self._runner:
                    await asyncio.gather(
                        *(ws.close(code=1001) for ws in list(self._sockets.values())), return_exceptions=True
                    )
                    await self._runner.cleanup()
                    self._runner = None
            finally:
                await self._notifications.stop()
        finally:
            try:
                if self.queue:
                    self.queue.recover()
            finally:
                if self.queue:
                    self.queue.close()
                    self.queue = None
                await super()._stop()

    def _dispatch_ready(self):
        return self._running and self.queue is not None

    async def _dispatch_incoming(self, item):
        # No socket or application wait inside the global ingress drain.
        anchor = self._store.inbound(item.dedup_key)
        route = self.config.match(item)
        app = self.config.apps[route.app] if route else None
        ttl = min(self.settings.budget.max_pending_age_seconds, app.reply_ttl if app else 0)
        self.queue.enqueue(
            app=app.id if app else "",
            anchor=item.dedup_key,
            binding=fingerprint(anchor["payload"]),
            session=route.session_id(item) if route else "",
            target=target(item.logical_id, item.chat_type, item.chat_id),
            policy=route.signature if route else "",
            created=anchor["created"],
            expires=anchor["created"] + ttl,
            limit=app.queue_limit if app else 0,
            denial=None if route else "no_unique_route",
        )
        if app:
            self._wake[app.id].set()

    def _current(self, row):
        app = self.config.apps.get(row["app"])
        if (
            not app
            or not self._running
            or not row["created"]
            <= time.time()
            < min(
                row["expires"],
                row["created"] + app.reply_ttl,
                row["created"] + self.settings.budget.max_pending_age_seconds,
            )
        ):
            return None
        anchor = self._store.inbound(row["anchor"])
        if (
            not anchor
            or anchor["state"] != "handed_off"
            or anchor["created"] != row["created"]
            or fingerprint(anchor["payload"]) != row["binding"]
        ):
            return None
        item = self._admitted_payload(anchor["payload"])
        route = self.config.match(item) if item else None
        if (
            not route
            or route.app != app.id
            or route.signature != row["policy"]
            or route.session_id(item) != row["session"]
            or item.dedup_key != row["anchor"]
            or target(item.logical_id, item.chat_type, item.chat_id) != row["target"]
        ):
            return None
        return item, route, anchor

    def _reply_admitted(self, reply_to, chat_id):
        bound = self._replies.get(asyncio.current_task())
        if not bound:
            return False
        app, task_id, reply_id = bound
        row = self.queue.task(app, task_id)
        delivery = self.queue.delivery(app, reply_id)
        return (
            row["state"] in EXECUTING
            and row["anchor"] == reply_to
            and row["target"] == chat_id
            and delivery["task_id"] == task_id
            and delivery["state"] == "sending"
            and "reply" in self.config.apps[app].permissions
            and self._current(row) is not None
        )

    async def _choose(self, kind, identifier):
        if kind != "private" or PUBLICATION.get():
            return await super()._choose(kind, identifier)
        bound = self._replies.get(asyncio.current_task())
        if not bound or not self._business_allowed():
            return None
        row = self.queue.task(*bound[:2])
        current = self._current(row)
        if not current:
            return None
        item, _, anchor = current
        if item.chat_type != "private" or item.chat_id != identifier:
            return None
        account = next(a for a in self.settings.accounts if a.id == item.physical_account)
        connection = self._connections[account.id]
        # A pause followed by allow must not give the old message a new admission revision.
        revision = json.loads(anchor["payload"])["_admission_revision"]
        if (
            connection.healthy
            and self._account_allowed(account.id, revision)
            and self._operational(account.id, row["target"])
        ):
            return account, connection, revision
        return None

    @web.middleware
    async def _guard(self, request, handler):
        try:
            auth = request.headers.getall("Authorization", [])
            candidate = b""
            if len(auth) == 1 and auth[0].startswith("Bearer ") and auth[0].isascii():
                candidate = hashlib.sha256(auth[0][7:].encode()).digest()
            app = None
            for key, digest in self._tokens.items():
                if hmac.compare_digest(candidate, digest):
                    app = self.config.apps[key]
            if app is None:
                raise Rejected(401, "unauthorized")
            if (
                request.headers.getall("Host", [])
                not in ([f"127.0.0.1:{self.config.port}"], [f"localhost:{self.config.port}"])
                or "Origin" in request.headers
            ):
                raise Rejected(403, "forbidden")
            _valid("?" not in request.raw_path and "Content-Encoding" not in request.headers)
            if not self._running:
                raise Rejected(503, "unavailable")
            if request.path.startswith("/v1/publications") or request.path == "/v1/status":
                _require(app, "notify")
            request[APP] = app
            return await handler(request)
        except Rejected as exc:
            return web.json_response({"error": exc.code}, status=exc.status)
        except web.HTTPException as exc:
            return web.json_response({"error": "request_rejected"}, status=exc.status)
        except Exception:
            return web.json_response({"error": "unavailable"}, status=503)

    async def _capabilities(self, request):
        app = request[APP]
        return web.json_response(
            {
                "version": 1,
                "app": app.id,
                "permissions": sorted(app.permissions),
                "visible_fields": sorted(app.visible_fields),
                "format": "text",
                "reply_limit": app.reply_limit,
                "reply_ttl": min(self.settings.budget.max_pending_age_seconds, app.reply_ttl),
                "concurrency": app.concurrency,
                "queue_limit": app.queue_limit,
                "notify_targets": sorted(app.publisher.targets) if app.publisher else [],
            }
        )

    async def _events(self, request):
        app = request[APP]
        _require(app, "subscribe")
        if app.id in self._sockets:
            raise Rejected(409, "already_connected")
        ws = web.WebSocketResponse(max_msg_size=4096, heartbeat=20, timeout=1, compress=False)
        self._sockets[app.id] = ws
        sender = None
        try:
            await ws.prepare(request)
            send_lock = asyncio.Lock()
            sender = asyncio.create_task(self._pump(app, ws, send_lock))
            async for msg in ws:
                try:
                    _valid(msg.type == WSMsgType.TEXT)
                    data = strict_json(msg.data)
                    _valid(
                        isinstance(data, dict) and set(data) == {"type", "task_id"} and data["type"] == "ack"
                    )
                    row = self._change(app, _identifier(data["task_id"]), "ack", {})
                    response = {"type": "ack", **_task_view(row)}
                except (ValueError, RecursionError, Rejected) as exc:
                    response = {
                        "type": "error",
                        "error": exc.code if isinstance(exc, Rejected) else "invalid_ack",
                    }
                async with send_lock:
                    await ws.send_json(response)
        finally:
            if sender:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)
            self._sockets.pop(app.id, None)
            self.queue.interrupted(app.id)
        return ws

    async def _pump(self, app, ws, send_lock):
        wake = self._wake[app.id]
        try:
            while self._running and not ws.closed:
                wake.clear()
                self.queue.expire()
                for row in self.queue.candidates(app.id, app.concurrency):
                    async with asyncio.timeout(3), send_lock:
                        # A previous write may have blocked past the deadline.
                        self.queue.expire()
                        row = self.queue.task(app.id, row["id"])
                        if row["state"] != "queued":
                            continue
                        current = self._current(row)
                        if not current:
                            self.queue.move(row, "denied", reason="admission_or_policy")
                            wake.set()
                            continue
                        item, route, _ = current
                        fields = asdict(item)
                        event = {
                            "version": 1,
                            "type": "message",
                            "task_id": row["id"],
                            "event_id": row["id"],
                            "session_id": row["session"],
                            "expires_at": row["expires"],
                            "project": route.project,
                            "role": route.role,
                            "message": {k: fields[k] for k in app.visible_fields},
                        }
                        claim = self.queue.move(row, "dispatching")
                        if not self._current(claim):
                            self.queue.move(claim, "denied", reason="admission_or_policy")
                            wake.set()
                            continue
                        await ws.send_json(event)
                    if self.queue.task(app.id, row["id"])["state"] == "dispatching":
                        self.queue.move(claim, "dispatched")
                try:
                    await asyncio.wait_for(wake.wait(), timeout=1)
                except TimeoutError:
                    pass
        except Exception:
            await ws.close(code=1011)

    def _change(self, app, task_id, action, body):
        self.queue.expire()
        row = self.queue.task(app.id, task_id)
        state = row["state"]
        result = None
        if action == "ack":
            _valid(not body)
            duplicate = state in EXECUTING
            if not duplicate and state not in DISPATCHED:
                raise Rejected()
            new = "accepted"
        elif action == "cancel":
            _valid(not body)
            duplicate = state == "cancelled"
            if not duplicate and state not in ACTIVE:
                raise Rejected()
            new = "cancelled"
        else:
            _require(app, "report")
            _valid(set(body) in ({"status"}, {"status", "result"}))
            new = body["status"]
            _valid(new in ("running", "waiting_input", "completed", "failed"))
            if "result" in body:
                _valid(new in ("completed", "failed"))
                result = _plain(body["result"], 4000)
            duplicate = state == new and row["result"] == result
            if not duplicate and state not in EXECUTING:
                raise Rejected()
        busy = self.queue.busy(task_id)
        if busy and not duplicate:
            raise Rejected(409, "delivery_in_progress")
        if not self._current(row):
            if state in ACTIVE and not busy:
                self.queue.move(row, "denied", reason="admission_or_policy")
                self._wake[app.id].set()
            raise Rejected(403, "inactive")
        if duplicate:
            return row
        self._wake[app.id].set()
        return self.queue.move(row, new, result=result)

    async def _task(self, request):
        app = request[APP]
        _require(app, "subscribe")
        task_id = _identifier(request.match_info["id"])
        action = request.match_info.get("action")
        if action:
            row = self._change(app, task_id, action, await _body(request))
        else:
            self.queue.expire()
            row = self.queue.task(app.id, task_id)
        return web.json_response(_task_view(row))

    async def _delivery(self, request):
        app = request[APP]
        _require(app, "reply")
        delivery = self.queue.delivery(app.id, _identifier(request.match_info["id"]))
        if not delivery:
            raise Rejected(404, "not_found")
        return web.json_response(_delivery_view(delivery))

    async def _reply(self, request):
        app = request[APP]
        _require(app, "reply")
        body = await _body(request)
        _valid(set(body) == {"event_id", "reply_id", "text"})
        task_id = _identifier(body["event_id"])
        reply_id = _identifier(body["reply_id"])
        text = _plain(body["text"], 4000)
        digest = fingerprint(text)
        previous = self.queue.delivery(app.id, reply_id)
        if previous:
            if previous["task_id"] != task_id or previous["digest"] != digest:
                raise Rejected(409, "reply_conflict")
            return web.json_response(_delivery_view(previous))
        self.queue.expire()
        row = self.queue.task(app.id, task_id)
        if row["state"] not in EXECUTING:
            raise Rejected()
        if self.queue.busy(task_id):
            raise Rejected(409, "delivery_in_progress")
        if not self._current(row):
            self.queue.move(row, "denied", reason="admission_or_policy")
            self._wake[app.id].set()
            raise Rejected(403, "inactive")
        self.queue.reserve(row, reply_id, digest, app.reply_limit)
        self.queue.sending(app.id, reply_id)
        owner = asyncio.current_task()
        self._replies[owner] = (app.id, task_id, reply_id)
        state = "uncertain"
        message_id = None
        try:
            result = await self.send(row["target"], text, reply_to=row["anchor"])
            if result.success and result.message_id:
                state, message_id = "sent", result.message_id
            else:
                key = self._delivery_key(row["anchor"], row["target"], text, row["anchor"])
                attempt = self._store.outbound(key)
                if not attempt or attempt["state"] == "failed":
                    state = "failed"
        finally:
            self._replies.pop(owner, None)
            delivery = self.queue.finish(
                app.id, reply_id, state, message_id, complete="report" not in app.permissions
            )
            self._wake[app.id].set()
        return web.json_response(_delivery_view(delivery))


async def serve(core):
    await core.connect()
    try:
        print(json.dumps({"gateway": "listening", "port": core.config.port}), flush=True)
        while True:
            await asyncio.sleep(1)
            if any(t.done() for t in core._tasks) or (
                core._notifications._worker and core._notifications._worker.done()
            ):
                raise RuntimeError("gateway worker stopped")
    finally:
        await core.disconnect()


def configure(parser):
    sub = parser.add_subparsers(dest="gateway_command", required=True)
    for command in ("validate", "serve"):
        sub.add_parser(command).add_argument("--config", required=True, type=Path)
    sub.add_parser("status").add_argument("--state", required=True)


def run(args, parser):
    stage = "reading gateway state"
    try:
        if args.gateway_command == "status":
            state = validate_state_path(args.state)
            print(json.dumps(GatewayStore.status(str(state) + ".gateway.sqlite3")))
            return
        stage = "validating gateway configuration"
        config = GatewayConfig.load(args.config)
        stage = "validating gateway credentials"
        core = GatewayCore(config, os.environ)
        if args.gateway_command == "validate":
            print(json.dumps({"valid": True, "applications": len(config.apps), "routes": len(config.routes)}))
            return
        stage = "running the gateway (check instance lock, state, listener and workers)"
        asyncio.run(serve(core))
    except KeyboardInterrupt:
        return
    except (ValueError, RuntimeError, OSError, sqlite3.Error):
        parser.error(f"failure while {stage}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    configure(parser)
    run(parser.parse_args(), parser)


if __name__ == "__main__":
    main()
