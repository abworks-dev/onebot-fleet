"""Static, deny-by-default routing for a single local Orca application."""

import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from .config import qq_id
from .gateway_config import strict_json, validate_state_path


def _require(condition):
    if not condition:
        raise ValueError("invalid Orca Bot policy")


def _name(value):
    _require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,127}", value))
    return value


def _bot_name(value):
    _require(
        isinstance(value, str)
        and 1 <= len(value) <= 128
        and value == value.strip()
        and value.isprintable()
        and not value.startswith("-")
        and not re.search(r"[\x00-\x1f\x7f-\x9f/\\]", value)
    )
    value.encode("utf-8")
    return value


def _bot_id(value):
    _require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,180}", value))
    return value


def _local(value):
    _require(isinstance(value, str) and not value.startswith(("//", "\\\\")))
    return validate_state_path(value)


@dataclass(frozen=True)
class Route:
    project: str
    role: str
    bot: str
    users: frozenset[str]
    group: str | None

    @classmethod
    def parse(cls, entry, bots):
        _require(
            isinstance(entry, dict)
            and set(entry)
            == {"project", "role", "bot", "users", "chat_type"}
            | ({"group"} if entry.get("chat_type") == "group" else set())
        )
        bot = _bot_name(entry["bot"])
        kind = entry["chat_type"]
        _require(kind in ("private", "group") and bot in bots)
        _require(bots[bot] == ("dedicated_low_privilege" if kind == "group" else "private"))
        _require(isinstance(entry["users"], list) and entry["users"])
        users = frozenset(qq_id(u) for u in entry["users"])
        _require(len(users) == len(entry["users"]))
        return cls(
            _name(entry["project"]),
            _name(entry["role"]),
            bot,
            users,
            qq_id(entry["group"]) if kind == "group" else None,
        )


@dataclass(frozen=True)
class OrcaConfig:
    enabled: bool
    port: int
    app: str
    token_env: str
    state_path: Path
    executable: Path
    agent: str
    concurrency: int
    routes: tuple[Route, ...]
    bot_ids: MappingProxyType = MappingProxyType({})

    @classmethod
    def from_mapping(cls, raw):
        try:
            _require(
                isinstance(raw, dict)
                and raw.keys()
                <= {
                    "enabled",
                    "host",
                    "port",
                    "app",
                    "token_env",
                    "state_path",
                    "executable",
                    "agent",
                    "concurrency",
                    "bots",
                    "routes",
                }
            )
            enabled = raw.get("enabled", False)
            _require(type(enabled) is bool and raw.get("host", "127.0.0.1") == "127.0.0.1")
            port, concurrency = raw["port"], raw.get("concurrency", 1)
            _require(
                type(port) is int
                and 1024 <= port <= 65535
                and type(concurrency) is int
                and 1 <= concurrency <= 32
            )
            _require(
                isinstance(raw["token_env"], str)
                and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", raw["token_env"])
            )
            executable = _local(raw["executable"])
            _require(executable.name.lower() in ("orca", "orca.exe", "orca-ide", "orca-ide.exe"))
            state = _local(raw["state_path"])
            _require(state != executable)
            raw_bots = raw.get("bots", {})
            _require(isinstance(raw_bots, dict))
            bots = {}
            bot_ids = {}
            for raw_bot, spec in raw_bots.items():
                name = _bot_name(raw_bot)
                if isinstance(spec, str):
                    policy = spec
                elif isinstance(spec, dict) and {"policy"} <= spec.keys() <= {"policy", "id"}:
                    policy = spec["policy"]
                    if "id" in spec:
                        pinned = _bot_id(spec["id"])
                        _require(pinned not in bot_ids.values())
                        bot_ids[name] = pinned
                else:
                    raise ValueError("invalid Orca Bot policy")
                _require(policy in ("private", "dedicated_low_privilege"))
                bots[name] = policy
            _require(len({b.casefold() for b in bots}) == len(bots))
            _require(isinstance(raw.get("routes", []), list))
            routes = tuple(Route.parse(r, bots) for r in raw.get("routes", []))
            _require(routes or not enabled)
            seen = set()
            for route in routes:
                for user in route.users:
                    key = (route.project, route.role, route.group, user)
                    _require(key not in seen)
                    seen.add(key)
            return cls(
                enabled,
                port,
                _name(raw["app"]),
                raw["token_env"],
                state,
                executable,
                _name(raw["agent"]),
                concurrency,
                routes,
                MappingProxyType(bot_ids),
            )
        except (TypeError, AttributeError, ValueError, KeyError):
            raise ValueError("invalid Orca Bot configuration") from None

    @classmethod
    def load(cls, path):
        try:
            return cls.from_mapping(strict_json(Path(path).read_text(encoding="utf-8")))
        except (ValueError, OSError, RecursionError):
            raise ValueError("cannot load Orca Bot configuration") from None

    def check_capabilities(self, caps):
        fields = {"text", "user_id", "chat_type"}
        if any(route.group for route in self.routes):
            fields.update({"chat_id", "mentioned_bots"})
        _require(caps["app"] == self.app and set(caps["permissions"]) == {"subscribe", "reply", "report"})
        _require(fields <= set(caps["visible_fields"]))

    def authorize(self, event):
        msg = event["message"]
        text = msg.get("text")
        user = msg.get("user_id")
        if not (
            self.enabled
            and isinstance(user, str)
            and isinstance(text, str)
            and text.strip()
            and len(text) <= 4000
            and "\x00" not in text
            and "[CQ:" not in text
            and not text.lstrip().startswith(("/", "!"))
        ):
            return None
        if msg.get("chat_type") == "private" and msg.get("chat_id", user) == user:
            group = None
        elif msg.get("chat_type") == "group":
            group = msg.get("chat_id")
            mentions = msg.get("mentioned_bots")
            if not (
                isinstance(group, str)
                and isinstance(mentions, list)
                and mentions
                and all(isinstance(m, str) and re.fullmatch("[1-9][0-9]*", m) for m in mentions)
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
