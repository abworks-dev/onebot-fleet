"""Strict local gateway policy. Configuration objects never contain token values."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit

from .config import Settings, qq_id
from .core import parse_target
from .publisher import PublisherClient, PublisherQuietHours, PublisherSettings

FIELDS = {
    "text",
    "user_id",
    "chat_type",
    "chat_id",
    "timestamp",
    "mentioned_bots",
    "logical_id",
    "physical_account",
}
PERMISSIONS = {"subscribe", "reply", "report", "notify"}


def _require(condition):
    if not condition:
        raise ValueError("invalid gateway policy")


def validate_state_path(value):
    _require(isinstance(value, (str, Path)))
    raw = str(value)
    # Check the original spelling before pathlib drops dot segments and separators.
    _require(raw == raw.strip() and not raw.endswith(("/", "\\")))
    tail = re.sub(r"^[A-Za-z]:(?=[/\\])", "", raw)
    _require(not re.search(r'[\x00-\x1f\x7f-\x9f<>:"|?*]', tail))
    for part in re.split(r"[/\\]", tail):
        _require(not part.endswith((".", " ")))
        device = part.partition(".")[0].rstrip(" ").upper()
        _require(not re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]", device))
    path = Path(raw)
    _require(path.is_absolute() and path.name)
    return path


def _keys(obj, required, optional=()):
    _require(isinstance(obj, dict) and set(required) <= obj.keys() <= set(required) | set(optional))


def _name(value):
    _require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value))
    return value


def _number(value, maximum, minimum=1):
    _require(type(value) is int and minimum <= value <= maximum)
    return value


def _subset(values, allowed):
    _require(isinstance(values, list) and all(isinstance(v, str) and v in allowed for v in values))
    _require(len(set(values)) == len(values))
    return frozenset(values)


def strict_json(raw):
    def unique(pairs):
        result = dict(pairs)
        _require(len(result) == len(pairs))
        return result

    def reject(_):
        raise ValueError("non-finite number")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject)


@dataclass(frozen=True)
class App:
    id: str
    token_env: str
    permissions: frozenset[str]
    visible_fields: frozenset[str]
    concurrency: int
    queue_limit: int
    reply_limit: int
    reply_ttl: int
    publisher: PublisherClient | None

    @classmethod
    def parse(cls, raw, fleet):
        _keys(
            raw,
            {"id", "token_env", "permissions"},
            {
                "visible_fields",
                "concurrency",
                "queue_limit",
                "reply_limit",
                "reply_ttl",
                "notify_targets",
                "max_per_hour",
                "quiet_hours",
            },
        )
        app_id = _name(raw["id"])
        env = raw["token_env"]
        _require(isinstance(env, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env))
        permissions = _subset(raw["permissions"], PERMISSIONS)
        fields = _subset(raw.get("visible_fields", []), FIELDS)
        publisher = None
        if "notify" in permissions:
            # A reply principal can never escape its anchor through a publication.
            _require(permissions == {"notify"} and not fields)
            quiet = PublisherQuietHours.from_mapping(raw["quiet_hours"]) if "quiet_hours" in raw else None
            publisher = PublisherClient(
                app_id, env, raw.get("notify_targets"), raw.get("max_per_hour", 6), quiet
            )
            for address in publisher.targets.values():
                _, kind, identifier = parse_target(address, fleet.logical_id)
                _require(identifier in (fleet.allowed_groups if kind == "group" else fleet.allowed_users))
        else:
            _require(
                "subscribe" in permissions
                and not {"notify_targets", "max_per_hour", "quiet_hours"} & raw.keys()
            )
        return cls(
            app_id,
            env,
            permissions,
            fields,
            _number(raw.get("concurrency", 1), 32),
            _number(raw.get("queue_limit", 64), 4096),
            _number(raw.get("reply_limit", 1), 16),
            _number(raw.get("reply_ttl", 900), 86400),
            publisher,
        )


@dataclass(frozen=True)
class Route:
    app: str
    project: str
    role: str
    priority: int
    users: tuple[str, ...]
    group: str | None
    session: str
    prefix: str
    mention: str | None

    @classmethod
    def parse(cls, raw, apps, fleet):
        _keys(
            raw,
            {"app", "project", "role", "priority", "users", "chat_type"},
            {"group", "session", "prefix", "mention"},
        )
        app = _name(raw["app"])
        _require(app in apps and "subscribe" in apps[app].permissions)
        _require(isinstance(raw["users"], list) and raw["users"])
        users = tuple(sorted(qq_id(u) for u in raw["users"]))
        _require(set(users) <= fleet.allowed_users and len(set(users)) == len(users))
        group = mention = None
        session = raw.get("session", "per_user")
        if raw["chat_type"] == "group":
            group = qq_id(raw.get("group"))
            _require(group in fleet.allowed_groups and session in ("shared", "per_user"))
            if "mention" in raw:
                mention = qq_id(raw["mention"])
                _require(mention in {a.id for a in fleet.accounts})
        else:
            _require(raw["chat_type"] == "private" and not {"group", "session", "mention"} & raw.keys())
        prefix = raw.get("prefix", "")
        _require(isinstance(prefix, str) and len(prefix) <= 256 and prefix == prefix.lstrip())
        prefix.encode()
        return cls(
            app,
            _name(raw["project"]),
            _name(raw["role"]),
            _number(raw["priority"], 1000000, 0),
            users,
            group,
            session,
            prefix,
            mention,
        )

    def matches(self, item):
        return (
            item.user_id in self.users
            and item.text.startswith(self.prefix)
            and (
                (self.group is None and item.chat_type == "private" and item.chat_id == item.user_id)
                or (
                    item.chat_type == "group"
                    and item.chat_id == self.group
                    and item.mentioned_bots
                    and (self.mention is None or self.mention in item.mentioned_bots)
                )
            )
        )

    def session_id(self, item):
        user = item.user_id if self.session == "per_user" else None
        return fingerprint(
            [self.app, self.project, self.role, item.logical_id, item.chat_type, item.chat_id, user]
        )

    @property
    def signature(self):
        return fingerprint(asdict(self))


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class GatewayConfig:
    fleet: Settings
    port: int
    apps: MappingProxyType
    routes: tuple[Route, ...]
    publisher: PublisherSettings

    @classmethod
    def from_mapping(cls, raw):
        try:
            _keys(raw, {"fleet", "port", "apps", "routes"}, {"host"})
            _require(raw.get("host", "127.0.0.1") == "127.0.0.1")
            port = _number(raw["port"], 65535, 1024)
            _require(
                not {"publisher", "group_sessions_per_user", "thread_sessions_per_user"} & raw["fleet"].keys()
            )
            validate_state_path(raw["fleet"]["state_path"])
            fleet = Settings.from_mapping(raw["fleet"])
            for account in fleet.accounts:
                url = urlsplit(account.ws_url)
                _require(
                    url.hostname == "127.0.0.1"
                    and url.port
                    and url.port != port
                    and re.fullmatch(r"wss?://127\.0\.0\.1:[0-9]+(?:/[a-zA-Z0-9_./-]*)?", account.ws_url)
                )
            _require(isinstance(raw["apps"], list) and raw["apps"] and isinstance(raw["routes"], list))
            apps = {}
            for entry in raw["apps"]:
                app = App.parse(entry, fleet)
                _require(app.id not in apps)
                apps[app.id] = app
            routes = tuple(Route.parse(r, apps, fleet) for r in raw["routes"])
            clients = tuple(a.publisher for a in apps.values() if a.publisher)
            return cls(
                fleet, port, MappingProxyType(apps), routes, PublisherSettings(bool(clients), port, clients)
            )
        except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
            raise ValueError("invalid gateway configuration") from None

    @classmethod
    def load(cls, path):
        try:
            path = Path(path)
            raw = path.read_text(encoding="utf-8")
            _require(path.suffix in {".json", ".toml"})
            return cls.from_mapping(tomllib.loads(raw) if path.suffix == ".toml" else strict_json(raw))
        except (OSError, ValueError, RecursionError):
            raise ValueError("cannot load gateway configuration") from None

    def credentials(self, environ):
        scoped = {}
        for account in self.fleet.accounts:
            token = account.resolve_token(environ)
            _require(token.isascii() and token.isprintable())
            scoped[account.token_env] = token
        for app in self.apps.values():
            token = environ.get(app.token_env)
            _require(
                isinstance(token, str)
                and re.fullmatch(r"[!-~]{32,512}", token)
                and token not in scoped.values()
            )
            scoped[app.token_env] = token
        return scoped

    def match(self, item):
        matches = [route for route in self.routes if route.matches(item)]
        if not matches:
            return None
        best = min(route.priority for route in matches)
        chosen = [route for route in matches if route.priority == best]
        return chosen[0] if len(chosen) == 1 else None

    @property
    def queue_path(self):
        return Path(str(self.fleet.state_path) + ".gateway.sqlite3")
