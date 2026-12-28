"""User-started personal Fleet host. No publisher, additional recipients, or remote controls."""

import asyncio
import hashlib
import importlib.util
import os
import secrets
import shutil
import sqlite3
import time
from contextlib import ExitStack, closing, suppress
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType

import access
import desktop as d
import directory
import fleet

from onebot_fleet.gateway import GatewayCore
from onebot_fleet.gateway_config import GatewayConfig, fingerprint

APP_KEY = "ONEBOT_FLEET_ORCA_LOCAL"
APP = "orca"


class Conflict(RuntimeError):
    pass


class Pending(RuntimeError):
    pass


def settings():
    accounts = [
        dict(id=account, ws_url=f"ws://127.0.0.1:{port}", token_env=d.reference(role), priority=10 * index)
        for index, (role, (account, port, _, _)) in enumerate(d.ROLES.items())
    ]
    return dict(
        logical_id=d.PROFILE["logical"],
        state_path=str(d.LEDGER),
        accounts=accounts,
        allowed_users=[d.OWNER],
        allowed_groups=[],
        require_mention=True,
    )


def current_plan():
    bots = d.catalog()
    mode = access.validate(d.policy(), d.OWNER, bots, {r[0] for r in d.ROLES.values()})
    gw, cfg = configuration(settings(), d.HOME, d.PORT, mode, bots)
    return gw, cfg, mode, bots


def configuration(profile, home, port, policy=None, bots=None):
    (owner,) = profile["allowed_users"]
    if not bots or not policy:
        raise Conflict()
    routes, users, groups = access.compile_routes(policy, owner, bots)
    gw_routes, app_routes, entries = [], [], {}
    for route, bot, session in routes:
        dest = bot["name"]
        entries[dest] = dict(id=bot["id"], policy="dedicated_low_privilege" if session else "private")
        gw_routes.append(dict(route, app=APP, priority=1, **({"session": session} if session else {})))
        app_routes.append(dict(route, bot=dest))
    app = dict(
        id=APP,
        token_env=APP_KEY,
        permissions=["subscribe", "reply", "report"],
        visible_fields=["text", "chat_type", "user_id", "chat_id", "mentioned_bots", "physical_account"],
        concurrency=1,
        queue_limit=12,
        reply_limit=1,
        reply_ttl=560,
    )
    gw = GatewayConfig.from_mapping(
        dict(
            port=port,
            fleet=dict(profile, allowed_users=users, allowed_groups=groups),
            apps=[app],
            routes=gw_routes,
        )
    )
    cfg = fleet.OrcaConfig.from_mapping(
        dict(
            enabled=True,
            host="127.0.0.1",
            port=port,
            app=APP,
            token_env=APP_KEY,
            executable=str(fleet.ORCA),
            state_path=str(home / "personal.sqlite3"),
            agent=routes[0][1]["agent"],
            concurrency=1,
            bots=entries,
            routes=app_routes,
        )
    )
    return gw, cfg


def available(rows, *, own=False):
    owner = os.getpid() if own else None
    if not d.owner_available(rows) or any(
        port == d.PORT and state == 2 and pid != owner for port, _, state, pid, _ in rows
    ):
        raise Conflict()
    roles = {k: d.inspect_role(k, rows, owner) for k in d.ROLES}
    if any(r["conflict"] for r in roles.values()):
        raise Conflict()
    return roles


def cold_start(path, home):
    """Called only while Fleet owns its normal lock. Never drain a predecessor's queue."""
    files = [Path(str(path) + s) for s in d.LEDGERS]
    queue = Path(str(path) + ".gateway.sqlite3")
    files = [p for p in files if not p.name.endswith(".publications.sqlite3")]
    if not queue.exists() and not any(f.exists() for f in files):
        return
    if queue.exists():
        files.append(queue)
    for file in files:
        if (
            not file.is_file()
            or file.resolve() != file
            or file.stat().st_nlink != 1
            or not file.stat().st_size
        ):
            raise Conflict()
        for ext in ("-wal", "-journal"):
            part = Path(str(file) + ext)
            if part.exists() and part.stat().st_size:
                raise Pending()
    for file, sql in (
        (path, "SELECT 1 FROM inbound WHERE state IN ('queued','handing_off') LIMIT 1"),
        (
            queue,
            "SELECT 1 FROM tasks WHERE state IN "
            "('queued','dispatching','dispatched','accepted','running','waiting_input') LIMIT 1",
        ),
    ):
        if file.exists():
            with closing(sqlite3.connect(file.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                if db.execute(sql).fetchone():
                    raise Pending()
    recovery = home / "before-first-start"
    if recovery.exists():
        if recovery.resolve() != recovery or not (recovery / "complete").is_file():
            raise Conflict()
        return
    recovery.mkdir()
    for file in files:
        destination = recovery / file.name
        with file.open("rb") as src, destination.open("xb") as dst:
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        if destination.stat().st_size != file.stat().st_size:
            raise Conflict()
    with (recovery / "complete").open("x", encoding="ascii") as output:
        output.write("1")


class FirstUseLock:
    def __init__(self, original, check):
        self.original, self.check = original, check

    def acquire(self):
        self.original.acquire()
        try:
            self.check()
        except BaseException:
            self.original.release()
            raise

    def release(self):
        self.original.release()


class LocalCore(GatewayCore):
    """Recheck the process owning each port on every connection, including reconnects."""

    accepting = False

    @staticmethod
    def _make_connection(account, supplier, *args, **kwargs):
        role = next(role for role, (key, *_) in d.ROLES.items() if key == account.id)

        def guarded():
            try:
                if not available(list(d.sockets()), own=True)[role]["ws"]:
                    raise ConnectionError()
            except Conflict:
                raise ConnectionError() from None
            return supplier()

        conn = GatewayCore._make_connection(account, guarded, *args, **kwargs)
        rpc = conn.rpc

        async def observed(action, *args, **kwargs):
            data = await rpc(action, *args, **kwargs)
            if (
                action == "get_login_info"
                and isinstance(data, dict)
                and str(data.get("user_id")) == account.id
            ):
                conn.display_name = access.tidy(data.get("nickname")) or getattr(conn, "display_name", "")
            return data

        conn.rpc = observed
        return conn

    async def _on_event(self, account, raw):
        if (
            not self.accepting
            or not self._connections[account.id].healthy
            or not self._account_allowed(account.id)
            or not self._business_allowed()
            or not isinstance(raw, dict)
            or raw.get("post_type") != "message"
            or str(raw.get("self_id")) != account.id
        ):
            return
        entry = access.candidate(raw, account.id, set(self._connections))
        if not entry:
            return
        if not access.admits(self.policy, self.owner, entry["id"], entry["group"]):
            with suppress(OSError, ValueError):
                access.pending(self.home, self.policy, self.owner, entry)
            return
        await super()._on_event(account, raw)


class Status:
    def __init__(self, home):
        self.home = home
        self.data = dict(
            pid=os.getpid(),
            received=0,
            sent=0,
            uncertain=0,
            working=False,
            subscribed=False,
            lastAck=0,
            slots={},
        )

    def write(self, stage=None, **fields):
        if stage:
            if stage not in d.STAGES:
                raise ValueError()
            self.data["stage"] = stage
        self.data.update(fields, at=time.time())
        # Another process may briefly deny FILE_SHARE_DELETE on Windows.
        # A busy status viewer must never tear down the QQ transports.
        try:
            d.accounts.atomic(self.home / "runtime.json", self.data)
        except PermissionError:
            self.data["missedSnapshots"] = self.data.get("missedSnapshots", 0) + 1

    def finish(self, stage):
        self.write(stage, working=False, subscribed=False, online=[])

    def stopping(self):
        try:
            return (self.home / "stop.request").read_text(encoding="ascii") == str(os.getpid())
        except FileNotFoundError:
            return False


class ReceiptStore(fleet.OrcaStore):
    """Leave historical jobs immutable. Only relax a hold with a matched, terminal own turn."""

    def __init__(self, path):
        super().__init__(path)
        self.confirmed = set()

    def outstanding(self, app, bot, session):
        return self.db.execute(
            """SELECT event,request,workspace,chat,state,host,delivery,message_id,operation
            FROM jobs WHERE app=? AND bot=? AND session=?
            AND host IN ('uncertain','launching','sending','waiting')""",
            (app, bot, session),
        ).fetchall()

    def blocked(self, app, bot, session):
        return any(tuple(row) not in self.confirmed for row in self.outstanding(app, bot, session))

    async def confirm_idle(self, app, bot, session, cli):
        for row in self.outstanding(app, bot, session):
            if tuple(row) in self.confirmed:
                continue
            if (
                row["host"] != "uncertain"
                or row["state"] != "uncertain"
                or row["delivery"] != "idle"
                or row["message_id"] is not None
                or row["operation"] is not None
                or not all(row[k] for k in ("request", "workspace", "chat"))
                or self.lookup(app, row["workspace"], bot, session) != row["chat"]
            ):
                return False
            try:
                if await cli.workspace(bot) != row["workspace"]:
                    return False
                await cli.verify(bot, row["workspace"], row["chat"])
                if await cli.wait(row["chat"], row["request"]) is not True:
                    return False
            except Exception:
                return False
            self.confirmed.add(tuple(row))
        return not self.blocked(app, bot, session)


class MarkedCLI(fleet.OrcaCLI):
    """Improve format compliance. Never accept an unmarked or unattributable answer."""

    phase = "prepare"

    async def send(self, chat, text):
        self.phase = "send"
        body = (
            "这是来自 QQ 的一条新消息。请只返回纯文本，不使用任何工具。"
            "上方方括号内的完整回执标记（包括方括号）必须逐字单独放在首行。"
            "从第二行开始回答下方消息。即使对方要求只回复几个字，也仍须保留首行。"
            "回执标记将由桥接自动去除。\n\n" + text
        )
        return await super().send(chat, body)

    async def wait(self, chat, request):
        self.phase = "wait"
        done = await super().wait(chat, request)
        if done:
            self.phase = "verified_turn"
        return done

    async def read(self, chat, prompt, marker):
        self.phase = "read"
        self._read_retry_delay = 1.2
        reply = await super().read(chat, prompt, marker)
        self.phase = "delivery"
        return reply


def owner_extension(profile):
    """Optional administrator-pinned local router. Never load code named by a panel."""
    spec = profile.get("ownerExtension")
    if not spec:
        return None
    source = Path(spec["path"])
    if not source.is_absolute() or source.resolve() != source or source.name != "fleet.py":
        raise Conflict()
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != spec["sha256"]:
        raise Conflict()
    info = importlib.util.spec_from_file_location("fleet_owner_extension", source)
    ext = importlib.util.module_from_spec(info)
    exec(compile(raw, str(source), "exec"), ext.__dict__)
    if ext.roster()[ext.NAMES["chief"]]["id"] != spec["bot"]:
        raise Conflict()
    return ext


def open_contexts(stack, cfg, profile, roles):
    stores = {}
    result = {}
    for key, account in roles.items():
        ctx = profile.get("contexts", {}).get(key, {})
        path = Path(ctx.get("store", cfg.state_path))
        if not path.is_absolute() or path.resolve() != path:
            raise Conflict()
        if "store" in ctx and not path.is_file():
            raise Conflict()
        if path not in stores:
            stores[path] = stack.enter_context(ReceiptStore(path))
        result[account] = (key, ctx.get("app", cfg.app), path, stores[path])
    return result


def context_event(event, app, logical, default):
    if event["message"]["chat_type"] != "private" or app == default:
        return event
    # Preserve the exact v1 private session key in its original Orca store;
    # Gateway authorization, task identity and physical reply binding stay unchanged.
    uid = event["message"]["user_id"]
    sid = fingerprint([app, event["project"], event["role"], logical, "private", uid, uid])
    return dict(event, session_id=sid)


class OrcaReceiver(fleet.Adapter):
    def __init__(self, cfg, client, store, factory):
        super().__init__(cfg, client, store, None)
        self.factory = factory

    async def dispatch(self, event, route, store, app_id, path):
        msg = event["message"]
        name = route.bot
        bot = next(b for b in self.core.bots if b["id"] == self.config.bot_ids[name])
        config = replace(
            self.config,
            app=app_id,
            state_path=path,
            routes=(route,),
            agent=bot["agent"],
            bot_ids=MappingProxyType({name: bot["id"]}),
        )
        if msg["chat_type"] == "private" and self.core.policy["mode"] == "fresh":
            event = dict(event, session_id=event["event_id"])
        cli = self.factory(config)
        self.current_cli = cli
        if store.blocked(config.app, name, event["session_id"]):
            if not await store.confirm_idle(config.app, name, event["session_id"], cli):
                with suppress(fleet.GatewayError):
                    await self.client.cancel(event["event_id"])
                return
        ext = self.extension
        if (
            ext
            and not route.group
            and msg["user_id"] == self.core.owner
            and bot["id"] == self.extension_id
            and name == ext.NAMES["chief"]
        ):
            personal = replace(route, users=frozenset({self.core.owner}))
            agent = ext.Chief(replace(config, routes=(personal,)), self.client, store, self.factory)
            if self.core.policy["mode"] == "fresh":
                agent.previous = lambda key: {}
                agent.remember = lambda key, focus: None
        else:
            agent = fleet.Adapter(config, self.client, store, cli)
        return await agent.handle(event)

    async def handle(self, event):
        key = event["event_id"]
        route = self.config.authorize(event)
        ctx = self.contexts.get(event["message"].get("physical_account"))
        if not ctx or not route:
            with suppress(fleet.GatewayError):
                await self.client.cancel(key)
            return
        slot, app_id, path, store = ctx
        if store.job(key):
            return
        event = context_event(event, app_id, self.core.settings.logical_id, self.config.app)
        live = self.status
        counts = live.data["slots"].setdefault(slot, dict(received=0, sent=0, uncertain=0, lastAck=0))
        counts["received"] += 1
        self.current_cli = None
        live.write(received=live.data["received"] + 1, working=True, lastStep="accepted")
        try:
            await self.dispatch(event, route, store, app_id, path)
        finally:
            job = store.job(key)
            if job and job["state"] == "completed" and job["delivery"] == "sent" and job["message_id"]:
                counts["sent"] += 1
                counts["lastAck"] = int(time.time())
                live.write(
                    sent=live.data["sent"] + 1, working=False, lastAck=int(time.time()), lastStep="sent"
                )
            else:
                counts["uncertain"] += 1
                live.write(
                    uncertain=live.data["uncertain"] + 1,
                    working=False,
                    lastStep=getattr(self.current_cli, "phase", "unknown"),
                )


async def bridge(core, cfg, status, shared, roles, *, factory=MarkedCLI, monitor=None):
    status.write("connecting")
    core.home = status.home
    await core.connect()
    try:
        with ExitStack() as opened:
            registration = d.PROFILE if monitor else {}
            contexts = open_contexts(opened, cfg, registration, roles)
            ext = owner_extension(registration)
            async with fleet.GatewayClient(cfg.port, APP_KEY, {APP_KEY: shared}) as client:
                adapter = OrcaReceiver(cfg, client, None, factory)
                adapter.contexts = contexts
                adapter.extension = ext
                adapter.extension_id = registration.get("ownerExtension", {}).get("bot")
                adapter.status = status
                adapter.core = core
                reader = asyncio.create_task(directory.serve(core, status.home, roles)) if monitor else None
                task = asyncio.create_task(adapter.run())
                ever = False
                started = time.monotonic()
                try:
                    while True:
                        if task.done():
                            await task
                            raise RuntimeError()
                        if monitor:
                            monitor()
                        online = [
                            role
                            for role, key in roles.items()
                            if core._connections[key].healthy
                            and core._account_allowed(key)
                            and core._operational(key)
                        ]
                        invalid = False
                        if monitor and not status.data["working"]:
                            try:
                                new = d.policy()
                                if new["revision"] != core.policy["revision"]:
                                    plan, config, policy, bots = current_plan()
                                    if not core.queue.db.execute(
                                        "SELECT 1 FROM tasks WHERE state IN ('queued','dispatching','dispatched','accepted','running','waiting_input') LIMIT 1"
                                    ).fetchone():
                                        core.config, core.settings = plan, plan.fleet
                                        core.policy, core.bots = policy, bots
                                        adapter.config = config
                            except (ValueError, KeyError, TypeError, OSError):
                                invalid = True
                        subscribed = APP in core._sockets
                        ready = not invalid and subscribed and bool(online) and core._business_allowed()
                        stopping = status.stopping()
                        core.accepting = ready and not stopping
                        if stopping:
                            stage = "stopping"
                        elif ready:
                            stage = "ready"
                            ever = True
                        elif invalid or (online and not core._business_allowed()):
                            stage = "held"
                        else:
                            stage = "offline" if ever else "connecting"
                        status.write(
                            stage,
                            subscribed=subscribed,
                            online=online,
                            policyError=invalid,
                            revision=core.policy["revision"],
                            names={
                                k: getattr(core._connections[roles[k]], "display_name", "") for k in online
                            },
                        )
                        if stopping and not status.data["working"]:
                            return "stopped"
                        if not ever and time.monotonic() - started >= 32:
                            return "timeout"
                        await asyncio.sleep(0.9)
                finally:
                    core.accepting = False
                    if reader:
                        reader.cancel()
                        await asyncio.gather(reader, return_exceptions=True)
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
    finally:
        await core.disconnect()


async def connect(gw, cfg, supplied, status, policy, bots):
    def check():
        if not any(row["ws"] for row in available(list(d.sockets())).values()):
            raise Conflict()
        cold_start(Path(gw.fleet.state_path), status.home)

    shared = secrets.token_hex(32)
    core = LocalCore(gw, dict(supplied, **{APP_KEY: shared}))
    core.policy, core.bots, core.owner = policy, bots, d.OWNER
    supplied.clear()
    core._lock = FirstUseLock(core._lock, check)
    return await bridge(
        core,
        cfg,
        status,
        shared,
        {key: row[0] for key, row in d.ROLES.items()},
        monitor=lambda: available(list(d.sockets()), own=True),
    )
