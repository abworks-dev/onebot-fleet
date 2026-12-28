"""Static, deny-by-default policy for the local Alma loopback bridge."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .config import qq_id
from .gateway_config import strict_json, validate_state_path

_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,127}")
_ENV_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TOKEN_RE = re.compile(r"[!-~]{32,512}")


def _require(condition):
    if not condition:
        raise ValueError("invalid Alma bridge policy")


def _name(value):
    _require(isinstance(value, str) and _NAME_RE.fullmatch(value))
    return value


def _env_name(value):
    _require(isinstance(value, str) and _ENV_RE.fullmatch(value))
    return value


def _local(value):
    _require(isinstance(value, str) and not value.startswith(("//", "\\\\")))
    return validate_state_path(value)


@dataclass(frozen=True)
class AlmaRoute:
    project: str
    role: str
    users: frozenset[str]
    group: str | None

    @classmethod
    def parse(cls, entry):
        _require(
            isinstance(entry, dict)
            and set(entry)
            == {"project", "role", "users", "chat_type"}
            | ({"group"} if entry.get("chat_type") == "group" else set())
        )
        kind = entry["chat_type"]
        _require(kind in ("private", "group"))
        _require(isinstance(entry["users"], list) and entry["users"])
        users = frozenset(qq_id(u) for u in entry["users"])
        _require(len(users) == len(entry["users"]))
        return cls(
            _name(entry["project"]),
            _name(entry["role"]),
            users,
            qq_id(entry["group"]) if kind == "group" else None,
        )


@dataclass(frozen=True)
class AlmaBridgeConfig:
    enabled: bool
    gateway_port: int
    bridge_port: int
    app: str
    account: str
    gateway_token_env: str
    bridge_token_env: str
    state_path: Path
    concurrency: int
    routes: tuple[AlmaRoute, ...]

    @classmethod
    def from_mapping(cls, raw):
        try:
            _require(
                isinstance(raw, dict)
                and raw.keys()
                <= {
                    "enabled",
                    "host",
                    "gateway_port",
                    "bridge_port",
                    "app",
                    "account",
                    "gateway_token_env",
                    "bridge_token_env",
                    "state_path",
                    "concurrency",
                    "routes",
                }
            )
            enabled = raw.get("enabled", False)
            _require(type(enabled) is bool and raw.get("host", "127.0.0.1") == "127.0.0.1")
            gateway_port = raw["gateway_port"]
            bridge_port = raw["bridge_port"]
            concurrency = raw.get("concurrency", 1)
            _require(
                type(gateway_port) is int
                and 1024 <= gateway_port <= 65535
                and type(bridge_port) is int
                and 1024 <= bridge_port <= 65535
                and gateway_port != bridge_port
                and type(concurrency) is int
                and 1 <= concurrency <= 32
            )
            app = _name(raw["app"])
            account = _name(raw.get("account", app))
            gateway_token_env = _env_name(raw["gateway_token_env"])
            bridge_token_env = _env_name(raw["bridge_token_env"])
            _require(gateway_token_env.lower() != bridge_token_env.lower())
            state_path = _local(raw["state_path"])
            raw_routes = raw.get("routes", [])
            _require(isinstance(raw_routes, list))
            routes = tuple(AlmaRoute.parse(r) for r in raw_routes)
            _require(routes or not enabled)
            seen = set()
            for route in routes:
                for user in route.users:
                    key = (route.project, route.role, route.group, user)
                    _require(key not in seen)
                    seen.add(key)
            return cls(
                enabled=enabled,
                gateway_port=gateway_port,
                bridge_port=bridge_port,
                app=app,
                account=account,
                gateway_token_env=gateway_token_env,
                bridge_token_env=bridge_token_env,
                state_path=state_path,
                concurrency=concurrency,
                routes=routes,
            )
        except (TypeError, AttributeError, ValueError, KeyError):
            raise ValueError("invalid Alma bridge configuration") from None

    @classmethod
    def load(cls, path):
        try:
            return cls.from_mapping(strict_json(Path(path).read_text(encoding="utf-8")))
        except (ValueError, OSError, RecursionError):
            raise ValueError("cannot load Alma bridge configuration") from None

    def bridge_token(self, environ):
        gw = environ.get(self.gateway_token_env)
        br = environ.get(self.bridge_token_env)
        if not (
            isinstance(gw, str)
            and _TOKEN_RE.fullmatch(gw)
            and isinstance(br, str)
            and _TOKEN_RE.fullmatch(br)
            and br != gw
        ):
            raise ValueError("invalid Alma bridge credentials")
        return br

    def check_capabilities(self, caps):
        fields = {"text", "user_id", "chat_type"}
        if any(route.group for route in self.routes):
            fields.update({"chat_id", "mentioned_bots"})
        _require(caps["app"] == self.app and set(caps["permissions"]) == {"subscribe", "reply", "report"})
        _require(fields <= set(caps["visible_fields"]))
        concurrency = caps.get("concurrency")
        _require(type(concurrency) is int and 1 <= concurrency <= self.concurrency)

    def authorize(self, event):
        msg = event["message"]
        text = msg.get("text")
        user = msg.get("user_id")
        if not (
            self.enabled
            and isinstance(user, str)
            and re.fullmatch(r"[1-9][0-9]*", user)
            and isinstance(text, str)
            and text.strip()
            and len(text) <= 4000
            and "\x00" not in text
            and "[CQ:" not in text
        ):
            return None
        if msg.get("chat_type") == "private" and msg.get("chat_id", user) == user:
            group = None
        elif msg.get("chat_type") == "group":
            group = msg.get("chat_id")
            mentions = msg.get("mentioned_bots")
            if not (
                isinstance(group, str)
                and re.fullmatch(r"[1-9][0-9]*", group)
                and isinstance(mentions, list)
                and mentions
                and all(isinstance(m, str) and re.fullmatch(r"[1-9][0-9]*", m) for m in mentions)
            ):
                return None
        else:
            return None
        return next(
            (
                r
                for r in self.routes
                if r.project == event["project"]
                and r.role == event["role"]
                and r.group == group
                and user in r.users
            ),
            None,
        )
