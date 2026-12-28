"""One authenticated loopback Gateway v1 application. No OneBot or host operations."""

import asyncio
import json
import math
import re
from contextlib import asynccontextmanager

import aiohttp

from .gateway_config import fingerprint, strict_json


class GatewayError(RuntimeError):
    """Only a numeric HTTP status crosses the application boundary."""

    def __init__(self, status=None):
        self.status = status
        super().__init__("gateway request rejected" if status else "gateway response unavailable")


def _require(ok):
    if not ok:
        raise GatewayError()


def _id(value):
    _require(
        isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", value) and value not in (".", "..")
    )
    return value


def _text(value):
    _require(isinstance(value, str) and value.strip() and len(value) <= 4000)
    return value


def reply_id(event_id, part="1"):
    """Stable for a single logical reply, even if its text changes."""
    return "fleet-" + fingerprint([_id(event_id), _id(part)])


def _object(raw):
    try:
        data = strict_json(raw)
    except (ValueError, RecursionError):
        raise GatewayError() from None
    _require(isinstance(data, dict))
    return data


async def _redirect(*_):
    # ws_connect follows redirects by default, including ones to another host.
    raise GatewayError()


class GatewayClient:
    def __init__(self, port, token_env, environ):
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("invalid local port")
        if not isinstance(token_env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_env):
            raise ValueError("invalid credential reference")
        token = environ.get(token_env)
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]{32,512}", token):
            raise ValueError("invalid application credential")
        self._base = f"http://127.0.0.1:{port}/v1/gateway"
        self._authorization = "Bearer " + token

    async def __aenter__(self):
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(_redirect)
        self._http = aiohttp.ClientSession(
            headers={"Authorization": self._authorization},
            json_serialize=lambda data: json.dumps(data, ensure_ascii=False),
            trace_configs=[trace],
            timeout=aiohttp.ClientTimeout(total=15, connect=3),
            trust_env=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            auto_decompress=False,
            skip_auto_headers={"Accept-Encoding"},
        )
        return self

    async def __aexit__(self, *_):
        await self._http.close()

    async def _request(self, path, body=None):
        try:
            async with self._http.request(
                "GET" if body is None else "POST", self._base + path, json=body, allow_redirects=False
            ) as response:
                if response.status != 200:
                    raise GatewayError(response.status)
                _require(
                    response.content_type == "application/json" and "Content-Encoding" not in response.headers
                )
                try:
                    await response.content.readexactly(65537)
                except asyncio.IncompleteReadError as exc:
                    return _object(exc.partial.decode("utf-8"))
                raise GatewayError()
        except GatewayError:
            raise
        except (aiohttp.ClientError, OSError, ValueError, RuntimeError):
            raise GatewayError() from None

    async def capabilities(self):
        caps = await self._request("/capabilities")
        _require(type(caps.get("version")) is int and caps["version"] == 1 and caps.get("format") == "text")
        _id(caps.get("app"))
        for key in ("permissions", "visible_fields"):
            _require(isinstance(caps.get(key), list) and all(isinstance(v, str) for v in caps[key]))
        return caps

    @asynccontextmanager
    async def events(self):
        """Yield a stream of messages. Use HTTP ack after durable local association."""
        try:
            ws = await self._http.ws_connect(
                self._base + "/events",
                compress=0,
                max_msg_size=65536,
                heartbeat=20,
                timeout=aiohttp.ClientWSTimeout(ws_close=2),
            )
        except aiohttp.WSServerHandshakeError as exc:
            raise GatewayError(exc.status) from None
        except (aiohttp.ClientError, OSError, ValueError, RuntimeError):
            raise GatewayError() from None
        try:
            yield self._messages(ws)
        finally:
            await ws.close()

    @staticmethod
    async def _messages(ws):
        async for frame in ws:
            _require(frame.type == aiohttp.WSMsgType.TEXT)
            data = _object(frame.data)
            expires = data.get("expires_at")
            _require(
                type(data.get("version")) is int
                and data["version"] == 1
                and data.get("type") == "message"
                and _id(data.get("event_id")) == data.get("task_id")
                and type(expires) in (int, float)
                and 0 < expires < math.inf
                and isinstance(data.get("message"), dict)
            )
            for key in ("session_id", "project", "role"):
                _id(data.get(key))
            yield data

    async def _task(self, task_id, action="", body=None):
        row = await self._request("/tasks/" + _id(task_id) + action, body)
        _require(row.get("task_id") == row.get("event_id") == task_id and isinstance(row.get("status"), str))
        return row

    async def task(self, task_id):
        return await self._task(task_id)

    async def ack(self, task_id):
        return await self._task(task_id, "/ack", {})

    async def cancel(self, task_id):
        return await self._task(task_id, "/cancel", {})

    async def status(self, task_id, status, result=None):
        _require(status in ("running", "waiting_input", "completed", "failed"))
        body = {"status": status}
        if result is not None:
            _require(status in ("completed", "failed"))
            body["result"] = _text(result)
        return await self._task(task_id, "/status", body)

    @staticmethod
    def _receipt(data, key, event_id):
        _require(data.get("reply_id") == key and _id(data.get("task_id")) == event_id)
        state = data.get("status")
        _require(state in ("pending", "sending", "sent", "failed", "uncertain"))
        message = data.get("message_id")
        if state == "sent":
            _require(isinstance(message, str) and re.fullmatch(r"-?[0-9]{1,64}", message))
        else:
            _require(message is None)
        return data

    async def delivery(self, event_id, key=None):
        key = reply_id(event_id) if key is None else _id(key)
        return self._receipt(await self._request("/deliveries/" + key), key, _id(event_id))

    async def reply(self, event_id, text, key=None):
        key = reply_id(event_id) if key is None else _id(key)
        body = {"event_id": _id(event_id), "reply_id": key, "text": _text(text)}
        try:
            row = await self._request("/replies", body)
        except GatewayError as exc:
            if exc.status and exc.status < 500:
                raise
            return await self.delivery(event_id, key)
        return self._receipt(row, key, event_id)
