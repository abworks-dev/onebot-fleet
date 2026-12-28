"""Offline tests for the Alma integration plugin and local loopback bridge.

Runs local Node.js in ES Module mode loading the actual staged alma_plugin_onebot_fleet
artifact via dynamic import() against real AlmaBridge, real GatewayCore, and mock OneBot
peers. Never touches real Alma, QQ, or NapCat.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from contextlib import asynccontextmanager, suppress
from importlib import import_module
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from test_gateway_integration import until

from hermes_onebot_fleet.cli import main as cli_main
from onebot_fleet.alma_bridge import AlmaBridge, serve
from onebot_fleet.alma_bridge_config import AlmaBridgeConfig
from onebot_fleet.alma_bridge_store import AlmaBridgeStore
from onebot_fleet.gateway import GatewayCore
from onebot_fleet.gateway_client import GatewayClient, GatewayError, reply_id
from onebot_fleet.gateway_config import GatewayConfig

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / "alma_plugin_onebot_fleet"
EXAMPLES = ROOT / "examples" / ("posix" if os.name == "posix" else "")
EXAMPLE_GATEWAY = EXAMPLES / "gateway-v08.json"
EXAMPLE_BRIDGE = EXAMPLES / "alma-bridge.json"

V08_ENV = {
    "DEMO_PRIMARY": "PRIMARY" * 6,
    "DEMO_BACKUP": "BACKUP" * 6,
    "DEMO_ORCA": "ORCA" * 10,
    "DEMO_ALMA_GATEWAY": "ALMAGW" * 8,
    "DEMO_ALMA_BRIDGE": "ALMABR" * 8,
    "DEMO_NOTIFY": "NOTIFY" * 8,
}

# Pure ES Module host double (.mjs): loads staged main.js via dynamic import(),
# matching official Alma plugin ESM runtime without CommonJS `require` or `module`.
_NODE_HOST_MJS = r"""
import readline from "node:readline";
import { pathToFileURL } from "node:url";

const pluginPath = process.argv[2];
const config = JSON.parse(process.argv[3]);

function emit(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

let sendFn = null;
let receiveMode = "queued";
let registrationDisposed = false;
let activation = null;
const logs = [];

const context = {
  settings: {
    get(key) {
      return Object.prototype.hasOwnProperty.call(config, key) ? config[key] : undefined;
    },
  },
  logger: {
    info(msg) { logs.push(["info", String(msg)]); },
    warn(msg) { logs.push(["warn", String(msg)]); },
    error(msg) { logs.push(["error", String(msg)]); },
  },
  channels: {
    register(def) {
      sendFn = def.send;
      emit({ type: "registered", id: def.id, name: def.name });
      return {
        async receive(msg) {
          emit({ type: "received", msg });
          if (receiveMode === "throw") {
            throw new Error("host_receive_failed");
          }
          if (receiveMode === "bogus") {
            return { status: "bogus_state" };
          }
          if (receiveMode === "string_queued") {
            return "queued";
          }
          return { status: receiveMode };
        },
        dispose() {
          registrationDisposed = true;
          emit({ type: "channel_disposed" });
        },
      };
    },
  },
};

(async () => {
  try {
    const mod = await import(pathToFileURL(pluginPath).href);
    if (typeof mod.activate !== "function") {
      throw new Error("esm_activate_export_missing");
    }
    activation = await mod.activate(context);
    emit({ type: "activated", esmExport: typeof mod.activate });
  } catch (err) {
    emit({ type: "activate_error", error: err && err.message ? err.message : String(err) });
    process.exit(0);
  }

  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  rl.on("line", async (line) => {
    const trimmed = line.trim();
    if (!trimmed) return;
    let cmd;
    try {
      cmd = JSON.parse(trimmed);
    } catch (_) {
      return;
    }
    if (cmd.cmd === "set_receive_mode") {
      receiveMode = cmd.mode;
      emit({ type: "ack", id: cmd.id });
    } else if (cmd.cmd === "send") {
      try {
        if (typeof sendFn !== "function") {
          throw new Error("send_not_registered");
        }
        const result = await sendFn(cmd.outbound);
        emit({ type: "send_result", id: cmd.id, ok: true, result });
      } catch (err) {
        emit({
          type: "send_result",
          id: cmd.id,
          ok: false,
          error: err && err.message ? err.message : String(err),
        });
      }
    } else if (cmd.cmd === "dispose") {
      try {
        if (activation && typeof activation.dispose === "function") {
          activation.dispose();
        }
      } finally {
        emit({ type: "disposed", id: cmd.id, registrationDisposed, logs });
      }
    } else if (cmd.cmd === "exit") {
      rl.close();
      process.exit(0);
    }
  });
})();
"""


def stage_alma_plugin(destination: Path) -> Path:
    """Invoke the real stage-alma CLI subcommand and return the staged main.js path."""
    prev_argv = sys.argv
    try:
        sys.argv = ["onebot-fleet", "stage-alma", "--destination", str(destination)]
        cli_main()
    finally:
        sys.argv = prev_argv
    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    return destination / manifest["main"]


class NodeAlmaHost:
    def __init__(self, script_path: Path, plugin_main: Path, settings: dict, env: dict[str, str]):
        self._script = script_path
        self._plugin_main = plugin_main
        self._settings = settings
        self._env = env
        self.proc = None
        self._reader = None
        self.received: list[dict] = []
        self.events: list[dict] = []
        self._waiters: dict[str, asyncio.Future] = {}
        self._activated = asyncio.Event()
        self.activate_error: str | None = None
        self._seq = 0

    async def start(self):
        self.proc = await asyncio.create_subprocess_exec(
            "node",
            str(self._script),
            str(self._plugin_main),
            json.dumps(self._settings),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self._env,
        )
        self._reader = asyncio.create_task(self._pump())
        await asyncio.wait_for(self._activated.wait(), timeout=8)
        return self

    async def _pump(self):
        assert self.proc and self.proc.stdout
        while True:
            raw = await self.proc.stdout.readline()
            if not raw:
                if not self._activated.is_set():
                    self.activate_error = "process_exited"
                    self._activated.set()
                break
            line = raw.decode("utf-8").strip()
            if not line:
                continue
            item = json.loads(line)
            self.events.append(item)
            kind = item.get("type")
            if kind == "activated":
                self._activated.set()
            elif kind == "activate_error":
                self.activate_error = item.get("error", "unknown")
                self._activated.set()
            elif kind == "received":
                self.received.append(item["msg"])
            elif "id" in item and item["id"] in self._waiters:
                fut = self._waiters.pop(item["id"])
                if not fut.done():
                    fut.set_result(item)

    async def _call(self, payload: dict) -> dict:
        self._seq += 1
        req_id = f"c{self._seq}"
        payload = {**payload, "id": req_id}
        fut = asyncio.get_running_loop().create_future()
        self._waiters[req_id] = fut
        assert self.proc and self.proc.stdin
        self.proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
        await self.proc.stdin.drain()
        return await asyncio.wait_for(fut, timeout=10)

    async def set_receive_mode(self, mode: str):
        await self._call({"cmd": "set_receive_mode", "mode": mode})

    async def send(self, outbound: dict) -> dict:
        return await self._call({"cmd": "send", "outbound": outbound})

    async def dispose(self) -> dict:
        return await self._call({"cmd": "dispose"})

    async def stop(self):
        if self.proc is not None and self.proc.returncode is None:
            with suppress(OSError, RuntimeError):
                assert self.proc.stdin
                self.proc.stdin.write((json.dumps({"cmd": "exit"}) + "\n").encode("utf-8"))
                await self.proc.stdin.drain()
            try:
                await asyncio.wait_for(self.proc.wait(), timeout=4)
            except TimeoutError:
                self.proc.kill()
                await self.proc.wait()
        if self._reader is not None:
            self._reader.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._reader


class V08Peer:
    def __init__(self, env=V08_ENV):
        self._env = env
        self.ws = {}
        self.sends = []
        self.members = []
        self.mode = "ack"

    async def handler(self, request):
        bot = request.match_info["bot"]
        key = "DEMO_PRIMARY" if bot == "10001" else "DEMO_BACKUP"
        assert request.headers["Authorization"] == "Bearer " + self._env[key]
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

    async def emit(self, text="hello", *, bot="10001", group=False, user=20002, at=True, ts=1700000100):
        segments = [{"type": "text", "data": {"text": text}}]
        if group and at:
            segments.insert(0, {"type": "at", "data": {"qq": "10001"}})
        await self.ws[bot].send_json(
            {
                "post_type": "message",
                "user_id": user,
                "self_id": int(bot),
                "time": ts,
                "message_id": int(bot) + len(self.sends) + 19,
                "message": segments,
                "message_type": "group" if group else "private",
                "group_id": 30001,
            }
        )


def bridge_settings(tmp_path: Path, gateway_port: int, bridge_port: int, **changes):
    raw = json.loads(EXAMPLE_BRIDGE.read_text(encoding="utf-8"))
    raw.update(
        enabled=True,
        gateway_port=gateway_port,
        bridge_port=bridge_port,
        state_path=str(tmp_path / "alma-bridge.sqlite3"),
    )
    raw.update(changes)
    return raw


def clean_node_env(bridge_token: str | None = None) -> dict[str, str]:
    env = {
        k: os.environ[k] for k in ("PATH", "Path", "SystemRoot", "WINDIR", "TEMP", "TMP") if k in os.environ
    }
    if bridge_token is not None:
        env["DEMO_ALMA_BRIDGE"] = bridge_token
    return env


@asynccontextmanager
async def running_v08_gateway(tmp_path: Path, ports, edit=None):
    peer = V08Peer()
    app = web.Application()
    app.router.add_get("/{bot}", peer.handler)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    onebot_port = ports()
    await web.TCPSite(runner, "127.0.0.1", onebot_port).start()
    raw = json.loads(EXAMPLE_GATEWAY.read_text(encoding="utf-8"))
    raw["port"] = ports()
    raw["fleet"]["state_path"] = str(tmp_path / "state.sqlite3")
    raw["fleet"]["budget"] = {"min_interval_seconds": 1, "target_interval_seconds": 1}
    for bot in raw["fleet"]["accounts"]:
        bot["ws_url"] = f"ws://127.0.0.1:{onebot_port}/" + bot["id"]
    if edit:
        edit(raw)
    config = GatewayConfig.from_mapping(raw)
    core = GatewayCore(config, V08_ENV)
    try:
        await core.connect()
        await until(lambda: all(c.healthy for c in core._connections.values()))
        yield core, peer
    finally:
        await core.disconnect()
        await runner.cleanup()


@asynccontextmanager
async def running_alma_stack(
    tmp_path: Path, ports, *, gateway_edit=None, bridge_changes=None, plugin_cfg=None
):
    script = tmp_path / "alma_host.mjs"
    script.write_text(_NODE_HOST_MJS, encoding="utf-8")
    staged_main = stage_alma_plugin(tmp_path / "staged_alma_plugin")
    async with running_v08_gateway(tmp_path, ports, edit=gateway_edit) as (core, peer):
        bport = ports()
        bcfg = AlmaBridgeConfig.from_mapping(
            bridge_settings(tmp_path, core.config.port, bport, **(bridge_changes or {}))
        )
        token = bcfg.bridge_token(V08_ENV)
        with AlmaBridgeStore(bcfg.state_path) as store:
            async with GatewayClient(bcfg.gateway_port, bcfg.gateway_token_env, V08_ENV) as gw_client:
                async with AlmaBridge(bcfg, gw_client, store, token) as bridge:
                    bridge._reply_poll_delay = 0.05
                    settings = {
                        "enabled": True,
                        "bridgePort": bport,
                        "tokenEnv": "DEMO_ALMA_BRIDGE",
                        "account": bcfg.account,
                        "retryInitialMs": 50,
                        "retryMaxMs": 200,
                        **(plugin_cfg or {}),
                    }
                    host = NodeAlmaHost(
                        script, staged_main, settings, clean_node_env(V08_ENV["DEMO_ALMA_BRIDGE"])
                    )
                    await host.start()
                    try:
                        if settings.get("enabled") is True and host.activate_error is None:
                            await until(lambda: "alma" in core._sockets)
                        yield core, peer, bridge, store, host
                    finally:
                        await host.stop()


def test_manifest_staged_artifact_and_examples_match_contract(tmp_path):
    staged_dir = tmp_path / "staged_alma"
    staged_main = stage_alma_plugin(staged_dir)
    assert sorted(p.name for p in staged_dir.iterdir()) == [
        "README.md",
        "main.js",
        "manifest.json",
        "package.json",
    ]
    manifest = json.loads((staged_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["type"] == "integration"
    assert manifest["author"] == {"name": "abworks-dev"}
    assert manifest["engines"]["alma"] == ">=0.4.3129"
    assert manifest["permissions"] == ["channels:register"]
    assert manifest["main"] == "main.js"
    assert manifest["activationEvents"] == ["onStartup"]
    assert manifest["version"] == "0.8.0"
    props = manifest["contributes"]["configuration"]["properties"]
    assert props["enabled"]["default"] is False
    assert "bridgeToken" not in props
    assert props["tokenEnv"]["default"] == "ONEBOT_FLEET_ALMA_BRIDGE_TOKEN"

    pkg = json.loads((staged_dir / "package.json").read_text(encoding="utf-8"))
    assert pkg["type"] == "module" and pkg["version"] == "0.8.0" and "dependencies" not in pkg
    main_src = staged_main.read_text(encoding="utf-8")
    assert "export async function activate(" in main_src
    assert "module.exports" not in main_src

    bcfg = AlmaBridgeConfig.load(EXAMPLE_BRIDGE)
    assert bcfg.enabled is False
    gcfg = GatewayConfig.load(EXAMPLE_GATEWAY)
    assert {"orca", "alma", "reminders"} == set(gcfg.apps)
    for secret in V08_ENV.values():
        assert secret not in (staged_dir / "manifest.json").read_text(encoding="utf-8")
        assert secret not in main_src


async def test_config_off_by_default_and_validation_rules(tmp_path):
    raw = bridge_settings(tmp_path, 18792, 18793)
    del raw["enabled"]
    cfg = AlmaBridgeConfig.from_mapping(raw)
    assert cfg.enabled is False
    with pytest.raises(ValueError):
        await serve(cfg, None, "X" * 40)
    assert not cfg.state_path.exists()

    for bad in (
        {"host": "localhost"},
        {"host": "0.0.0.0"},
        {"enabled": 1},
        {"gateway_port": True},
        {"bridge_port": 18792},
        {"bridge_port": 80},
        {"concurrency": 33},
        {"gateway_token_env": "DEMO_ALMA_BRIDGE"},
        {"bridge_token_env": "bad env"},
        {"token": "hardcoded"},
        {"enabled": True, "routes": []},
        {"routes": raw["routes"] * 2},
        {"state_path": "relative.sqlite3"},
    ):
        with pytest.raises(ValueError):
            AlmaBridgeConfig.from_mapping(raw | bad)

    enabled_cfg = AlmaBridgeConfig.from_mapping(bridge_settings(tmp_path, 18792, 18793))
    with pytest.raises(ValueError):
        enabled_cfg.bridge_token({"DEMO_ALMA_GATEWAY": "A" * 40, "DEMO_ALMA_BRIDGE": "A" * 40})
    with pytest.raises(ValueError):
        enabled_cfg.bridge_token({"DEMO_ALMA_GATEWAY": "A" * 40, "DEMO_ALMA_BRIDGE": "short"})
    assert enabled_cfg.bridge_token(V08_ENV) == V08_ENV["DEMO_ALMA_BRIDGE"]


@pytest.mark.parametrize(
    "module", ["onebot_fleet.alma_bridge", "onebot_fleet.cli", "hermes_onebot_fleet.cli"]
)
def test_offline_entrypoints_and_redaction(module, tmp_path, monkeypatch, capsys):
    config = tmp_path / "alma-bridge.json"
    config.write_text(json.dumps(bridge_settings(tmp_path, 18792, 18793, enabled=False)), encoding="utf-8")
    argv = [module] + ([] if module.endswith("alma_bridge") else ["alma-bridge"])
    monkeypatch.setenv("DEMO_ALMA_GATEWAY", V08_ENV["DEMO_ALMA_GATEWAY"])
    monkeypatch.setenv("DEMO_ALMA_BRIDGE", V08_ENV["DEMO_ALMA_BRIDGE"])
    monkeypatch.setattr(sys, "argv", [*argv, "validate", "--config", str(config)])
    main = import_module(module).main
    main()
    assert json.loads(capsys.readouterr().out) == {"valid": True, "enabled": False, "routes": 2}
    monkeypatch.setattr(sys, "argv", [*argv, "serve", "--config", str(config)])
    with pytest.raises(SystemExit):
        main()
    err = capsys.readouterr().err
    assert V08_ENV["DEMO_ALMA_GATEWAY"] not in err and V08_ENV["DEMO_ALMA_BRIDGE"] not in err
    assert not (tmp_path / "alma-bridge.sqlite3").exists()


def test_store_wal_full_lock_recovery_and_no_bodies(tmp_path):
    path = tmp_path / "alma-bridge.sqlite3"
    with AlmaBridgeStore(path) as store:
        assert store.db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert store.db.execute("PRAGMA synchronous").fetchone()[0] == 2
        with pytest.raises((RuntimeError, OSError)):
            with AlmaBridgeStore(path):
                pytest.fail()
        ev1 = {"event_id": "e1", "session_id": "s1", "expires_at": time.time() + 120}
        ev2 = {"event_id": "e2", "session_id": "s2", "expires_at": time.time() + 120}
        assert store.claim(
            "alma",
            ev1,
            anchor="obfa_" + "1" * 32,
            chat_id="private:20002:s1",
            kind="private",
            sender="20002",
            account="alma",
        )
        assert not store.claim(
            "alma",
            ev1,
            anchor="obfa_" + "2" * 32,
            chat_id="private:20002:s1",
            kind="private",
            sender="20002",
            account="alma",
        )
        assert store.claim(
            "alma",
            ev2,
            anchor="obfa_" + "3" * 32,
            chat_id="private:20002:s2",
            kind="private",
            sender="20002",
            account="alma",
        )
        store.record_handoff("obfa_" + "3" * 32, "queued")
        store.begin_delivery("obfa_" + "3" * 32, "digest-abc")
    with AlmaBridgeStore(path) as store:
        r1 = store.by_event("e1")
        r2 = store.by_event("e2")
        assert r1["state"] == "uncertain" and r1["handoff"] == "uncertain"
        assert r2["state"] == "uncertain" and r2["delivery"] == "uncertain"
        assert r2["reply"] == reply_id("e2")
        store.db.execute("PRAGMA user_version=9")
    with pytest.raises(ValueError):
        with AlmaBridgeStore(path):
            pytest.fail()


async def test_bridge_http_security_guards(tmp_path, unused_tcp_port_factory):
    async with running_v08_gateway(tmp_path, unused_tcp_port_factory) as (core, _):
        bport = unused_tcp_port_factory()
        bcfg = AlmaBridgeConfig.from_mapping(bridge_settings(tmp_path, core.config.port, bport))
        token = bcfg.bridge_token(V08_ENV)
        base = f"http://127.0.0.1:{bport}"
        auth = {"Authorization": "Bearer " + token}
        with AlmaBridgeStore(bcfg.state_path) as store:
            async with (
                GatewayClient(bcfg.gateway_port, bcfg.gateway_token_env, V08_ENV) as gw_client,
                AlmaBridge(bcfg, gw_client, store, token),
                aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as http,
            ):
                for headers, path, status in [
                    ({}, "/v1/alma/capabilities", 401),
                    ({"Authorization": "Bearer wrong" + "x" * 32}, "/v1/alma/capabilities", 401),
                    (
                        {"Authorization": "Bearer " + V08_ENV["DEMO_ALMA_GATEWAY"]},
                        "/v1/alma/capabilities",
                        401,
                    ),
                    (list(auth.items()) * 2, "/v1/alma/capabilities", 401),
                    ({**auth, "Host": "evil.invalid"}, "/v1/alma/capabilities", 403),
                    ({**auth, "Origin": "https://evil.example"}, "/v1/alma/capabilities", 403),
                    ({**auth, "Origin": "null"}, "/v1/alma/capabilities", 403),
                    (auth, "/v1/alma/capabilities?token=x", 400),
                    ({**auth, "Content-Encoding": "gzip"}, "/v1/alma/capabilities", 400),
                    (auth, "/v1/alma/rpc", 404),
                    (auth, "/v1/gateway/events", 404),
                ]:
                    async with http.get(base + path, headers=headers) as res:
                        assert res.status == status, (path, res.status)
                        body = await res.text()
                        assert token not in body and V08_ENV["DEMO_ALMA_GATEWAY"] not in body

                async with http.post(
                    base + "/v1/alma/handoffs", headers={**auth, "Content-Type": "text/plain"}, data="{}"
                ) as res:
                    assert res.status == 415
                async with http.post(
                    base + "/v1/alma/handoffs",
                    headers={**auth, "Content-Type": "application/json"},
                    data='{"anchor":"a","anchor":"a","status":"queued"}',
                ) as res:
                    assert res.status == 400
                async with http.post(
                    base + "/v1/alma/handoffs",
                    headers=auth,
                    json={"anchor": "obfa_" + "a" * 32, "status": "queued", "extra": True},
                ) as res:
                    assert res.status == 400

                async with http.get(base + "/v1/alma/events", headers=auth) as first:
                    assert first.status == 200
                    ready = json.loads((await first.content.readline()).decode("utf-8"))
                    assert ready == {"type": "ready", "account": "alma"}
                    async with http.get(base + "/v1/alma/events", headers=auth) as second:
                        assert second.status == 409


async def test_real_plugin_private_and_group_end_to_end(tmp_path, unused_tcp_port_factory):
    async with running_alma_stack(tmp_path, unused_tcp_port_factory) as (core, peer, bridge, store, host):
        # Verify ESM dynamic import activated cleanly.
        assert any(ev.get("type") == "activated" and ev.get("esmExport") == "function" for ev in host.events)

        # 1) Private message via backup bot 10002 -> queued (handoff only, NOT completed) -> anchored reply.
        await peer.emit("hello alma", bot="10002", group=False, user=20002, ts=1700000101)
        await until(lambda: len(host.received) == 1)
        msg1 = host.received[0]
        assert msg1["kind"] == "private"
        assert msg1["sender"]["id"] == "20002"
        assert msg1["mentioned"] is False
        assert msg1["account"] == "alma"
        assert msg1["text"] == "hello alma"
        assert msg1["id"].startswith("obfa_")

        await until(lambda: (row := store.by_anchor(msg1["id"])) is not None and row["handoff"] == "queued")
        row1 = store.by_anchor(msg1["id"])
        await until(lambda: core.queue.task("alma", row1["event"])["state"] == "running")
        assert row1["state"] == "handed_off" and row1["delivery"] == "idle"
        assert peer.sends == []

        sent1 = await host.send(
            {
                "replyTo": msg1["id"],
                "chatId": msg1["chatId"],
                "kind": "private",
                "account": "alma",
                "text": "alma private reply",
            }
        )
        assert sent1["ok"] is True
        assert sent1["result"] == {"status": "sent", "messageId": "1"}
        assert peer.sends == [
            (
                "10002",
                "send_private_msg",
                {"user_id": 20002, "message": [{"type": "text", "data": {"text": "alma private reply"}}]},
            )
        ]
        assert store.by_anchor(msg1["id"])["state"] == "completed"
        assert core.queue.task("alma", row1["event"])["state"] == "completed"

        raw_db = store.path.read_bytes()
        assert b"hello alma" not in raw_db and b"alma private reply" not in raw_db
        assert V08_ENV["DEMO_ALMA_BRIDGE"].encode() not in raw_db

        # Respect FleetCore's 1s shared send budget spacing before the next OneBot send.
        await asyncio.sleep(1.05)

        # 2) Second private message from same user preserves stable chatId with a fresh anchor.
        await peer.emit("second msg", bot="10002", group=False, user=20002, ts=1700000102)
        await until(lambda: len(host.received) == 2)
        msg2 = host.received[1]
        assert msg2["chatId"] == msg1["chatId"] and msg2["id"] != msg1["id"]
        await until(lambda: (row := store.by_anchor(msg2["id"])) is not None and row["handoff"] == "queued")
        sent2 = await host.send(
            {
                "replyTo": msg2["id"],
                "chatId": msg2["chatId"],
                "kind": "private",
                "account": "alma",
                "text": "second reply",
            }
        )
        assert sent2["ok"] is True and sent2["result"] == {"status": "sent", "messageId": "2"}

        await asyncio.sleep(1.05)

        # 3) Group message with @10001 -> Alma returns "waiting" -> Gateway waiting_input -> reply succeeds.
        await host.set_receive_mode("waiting")
        await peer.emit("group question", bot="10001", group=True, user=20001, at=True, ts=1700000103)
        await until(lambda: len(host.received) == 3)
        msg3 = host.received[2]
        assert msg3["kind"] == "group"
        assert msg3["mentioned"] is True
        assert msg3["sender"]["id"] == "20001"
        assert msg3["chatId"] != msg1["chatId"]
        await until(lambda: (row := store.by_anchor(msg3["id"])) is not None and row["handoff"] == "waiting")
        row3 = store.by_anchor(msg3["id"])
        await until(lambda: core.queue.task("alma", row3["event"])["state"] == "waiting_input")
        sent3 = await host.send(
            {
                "replyTo": msg3["id"],
                "chatId": msg3["chatId"],
                "kind": "group",
                "account": "alma",
                "text": "group answer",
            }
        )
        assert sent3["ok"] is True and sent3["result"] == {"status": "sent", "messageId": "3"}
        assert peer.sends[-1][1] == "send_group_msg"
        assert peer.sends[-1][2]["group_id"] == 30001


@pytest.mark.parametrize(
    ("mode", "expected_handoff", "expected_gw_state"),
    [
        ("ignored", "ignored", "cancelled"),
        ("busy", "busy", "failed"),
        ("duplicate", "duplicate", "cancelled"),
        ("throw", "uncertain", "cancelled"),
        ("bogus", "uncertain", "cancelled"),
    ],
)
async def test_receive_outcomes_block_reply(
    tmp_path, unused_tcp_port_factory, mode, expected_handoff, expected_gw_state
):
    async with running_alma_stack(tmp_path, unused_tcp_port_factory) as (core, peer, bridge, store, host):
        await host.set_receive_mode(mode)
        await peer.emit("check outcome", bot="10001", group=False, user=20002, ts=1700000200)
        await until(lambda: len(host.received) == 1)
        msg = host.received[0]
        await until(
            lambda: (row := store.by_anchor(msg["id"])) is not None and row["handoff"] == expected_handoff
        )
        row = store.by_anchor(msg["id"])
        await until(lambda: core.queue.task("alma", row["event"])["state"] == expected_gw_state)
        res = await host.send(
            {
                "replyTo": msg["id"],
                "chatId": msg["chatId"],
                "kind": "private",
                "account": "alma",
                "text": "must not send",
            }
        )
        assert res["ok"] is False
        assert peer.sends == []


async def test_outbound_rejections_proactive_chunks_attachments_mismatches_expiry_revocation(
    tmp_path, unused_tcp_port_factory
):
    async with running_alma_stack(tmp_path, unused_tcp_port_factory) as (core, peer, bridge, store, host):
        await peer.emit("anchor one", bot="10001", group=False, user=20002, ts=1700000300)
        await until(lambda: len(host.received) == 1)
        msg = host.received[0]
        await until(lambda: (row := store.by_anchor(msg["id"])) is not None and row["handoff"] == "queued")
        valid = {
            "replyTo": msg["id"],
            "chatId": msg["chatId"],
            "kind": "private",
            "account": "alma",
            "text": "first chunk",
        }
        for bad_outbound, expected_err in [
            (
                {"chatId": msg["chatId"], "kind": "private", "account": "alma", "text": "proactive"},
                "reply_to_required",
            ),
            ({**valid, "replyTo": ""}, "reply_to_required"),
            ({**valid, "replyTo": "obfa_" + "f" * 32}, "unknown_reply_anchor"),
            ({**valid, "replyTo": "forged-id"}, "unknown_reply_anchor"),
            ({**valid, "chatId": "private:20001:other"}, "anchor_target_mismatch"),
            ({**valid, "kind": "group"}, "anchor_target_mismatch"),
            ({**valid, "account": "other"}, "anchor_target_mismatch"),
            ({**valid, "attachments": [{"type": "image", "url": "file:///x"}]}, "attachments_not_supported"),
            ({**valid, "attachment": {"type": "image", "url": "file:///x"}}, "attachments_not_supported"),
            ({**valid, "files": ["a.txt"]}, "attachments_not_supported"),
            ({**valid, "file": "a.txt"}, "attachments_not_supported"),
            ({**valid, "media": {"kind": "audio"}}, "attachments_not_supported"),
            ({**valid, "images": ["img.png"]}, "attachments_not_supported"),
            ({**valid, "image": "img.png"}, "attachments_not_supported"),
            ({**valid, "audio": "clip.mp3"}, "attachments_not_supported"),
            ({**valid, "video": "clip.mp4"}, "attachments_not_supported"),
            ({**valid, "voice": "voice.ogg"}, "attachments_not_supported"),
            ({**valid, "sticker": "stk-1"}, "attachments_not_supported"),
            ({**valid, "segments": [{"type": "image"}]}, "attachments_not_supported"),
            ({**valid, "text": "   "}, "invalid_reply_text"),
            ({**valid, "text": "[CQ:image,file=a]"}, "invalid_reply_text"),
            ({**valid, "text": "a" * 4001}, "invalid_reply_text"),
        ]:
            res = await host.send(bad_outbound)
            assert res["ok"] is False and res["error"] == expected_err, (bad_outbound, res)
        assert peer.sends == []

        ok_res = await host.send(valid)
        assert ok_res["ok"] is True and ok_res["result"]["messageId"] == "1"
        chunk_no_anchor = await host.send(
            {"chatId": msg["chatId"], "kind": "private", "account": "alma", "text": "second chunk"}
        )
        assert chunk_no_anchor["ok"] is False and chunk_no_anchor["error"] == "reply_to_required"
        chunk_reuse = await host.send({**valid, "text": "second chunk reusing anchor"})
        assert chunk_reuse["ok"] is False and chunk_reuse["error"] == "anchor_already_used"
        assert len(peer.sends) == 1

        # Revocation (pause + allow) before send must fail closed.
        await peer.emit("revoked msg", bot="10001", group=False, user=20002, ts=1700000301)
        await until(lambda: len(host.received) == 2)
        msg_rev = host.received[1]
        await until(
            lambda: (row := store.by_anchor(msg_rev["id"])) is not None and row["handoff"] == "queued"
        )
        core._admission.change("10001", "pause", "test")
        core._admission.change("10001", "allow", "test")
        rev_res = await host.send(
            {
                "replyTo": msg_rev["id"],
                "chatId": msg_rev["chatId"],
                "kind": "private",
                "account": "alma",
                "text": "too late",
            }
        )
        assert rev_res["ok"] is False
        assert len(peer.sends) == 1

        # Expiry before send must fail closed.
        await peer.emit("expiring msg", bot="10002", group=False, user=20002, ts=1700000302)
        await until(lambda: len(host.received) == 3)
        msg_exp = host.received[2]
        await until(
            lambda: (row := store.by_anchor(msg_exp["id"])) is not None and row["handoff"] == "queued"
        )
        with store.db as db:
            db.execute("UPDATE events SET expires=? WHERE anchor=?", (time.time() - 5, msg_exp["id"]))
        exp_res = await host.send(
            {
                "replyTo": msg_exp["id"],
                "chatId": msg_exp["chatId"],
                "kind": "private",
                "account": "alma",
                "text": "expired reply",
            }
        )
        assert exp_res["ok"] is False
        assert store.by_anchor(msg_exp["id"])["state"] == "expired"
        assert len(peer.sends) == 1


@pytest.mark.parametrize(("mode", "expected_delivery"), [("reject", "failed"), ("drop", "uncertain")])
async def test_onebot_failure_modes_never_report_success(
    tmp_path, unused_tcp_port_factory, mode, expected_delivery
):
    async with running_alma_stack(tmp_path, unused_tcp_port_factory) as (core, peer, bridge, store, host):
        await peer.emit("trigger failure", bot="10001", group=False, user=20002, ts=1700000400)
        await until(lambda: len(host.received) == 1)
        msg = host.received[0]
        await until(lambda: (row := store.by_anchor(msg["id"])) is not None and row["handoff"] == "queued")
        peer.mode = mode
        res = await host.send(
            {
                "replyTo": msg["id"],
                "chatId": msg["chatId"],
                "kind": "private",
                "account": "alma",
                "text": "attempt",
            }
        )
        assert res["ok"] is False
        row = store.by_anchor(msg["id"])
        assert row["delivery"] == expected_delivery and row["state"] == expected_delivery
        assert len(peer.sends) == 1


async def test_lost_gateway_reply_response_queries_same_reply_id_and_uncertain_fallback(
    tmp_path, unused_tcp_port_factory
):
    async with running_alma_stack(tmp_path, unused_tcp_port_factory) as (core, peer, bridge, store, host):
        orig_request = bridge.client._request
        seen_paths: list[str] = []

        async def drop_reply_once(path, body=None):
            seen_paths.append(path)
            resp = await orig_request(path, body)
            if path == "/replies" and seen_paths.count("/replies") == 1:
                raise GatewayError()
            return resp

        bridge.client._request = drop_reply_once
        await peer.emit("lost post ok", bot="10001", group=False, user=20002, ts=1700000500)
        await until(lambda: len(host.received) == 1)
        msg1 = host.received[0]
        await until(lambda: (row := store.by_anchor(msg1["id"])) is not None and row["handoff"] == "queued")
        r1 = await host.send(
            {
                "replyTo": msg1["id"],
                "chatId": msg1["chatId"],
                "kind": "private",
                "account": "alma",
                "text": "recovered once",
            }
        )
        assert r1["ok"] is True and r1["result"] == {"status": "sent", "messageId": "1"}
        row1 = store.by_anchor(msg1["id"])
        assert f"/deliveries/{row1['reply']}" in seen_paths
        assert len(peer.sends) == 1

        async def fail_reply_and_lookup(path, body=None):
            if path == "/replies" or path.startswith("/deliveries/"):
                raise GatewayError()
            return await orig_request(path, body)

        bridge.client._request = fail_reply_and_lookup
        await peer.emit("lost both", bot="10001", group=False, user=20002, ts=1700000501)
        await until(lambda: len(host.received) == 2)
        msg2 = host.received[1]
        await until(lambda: (row := store.by_anchor(msg2["id"])) is not None and row["handoff"] == "queued")
        r2 = await host.send(
            {
                "replyTo": msg2["id"],
                "chatId": msg2["chatId"],
                "kind": "private",
                "account": "alma",
                "text": "ambiguous",
            }
        )
        assert r2["ok"] is False
        row2 = store.by_anchor(msg2["id"])
        assert row2["delivery"] == "uncertain" and row2["state"] == "uncertain"
        assert len(peer.sends) == 1


async def test_bridge_restart_turns_in_flight_uncertain_and_blocks_retry(tmp_path, unused_tcp_port_factory):
    async with running_v08_gateway(tmp_path, unused_tcp_port_factory) as (core, peer):
        bport = unused_tcp_port_factory()
        bcfg = AlmaBridgeConfig.from_mapping(bridge_settings(tmp_path, core.config.port, bport))
        token = bcfg.bridge_token(V08_ENV)
        anchor = "obfa_" + "9" * 32
        with AlmaBridgeStore(bcfg.state_path) as store:
            ev = {"event_id": "evt-crash", "session_id": "sess-crash", "expires_at": time.time() + 180}
            store.claim(
                "alma",
                ev,
                anchor=anchor,
                chat_id="private:20002:sess-crash",
                kind="private",
                sender="20002",
                account="alma",
            )
            store.record_handoff(anchor, "queued")
            store.begin_delivery(anchor, "same-digest")
        # Restart bridge over the same SQLite state -> recovers to uncertain and refuses any reply.
        with AlmaBridgeStore(bcfg.state_path) as restarted_store:
            row = restarted_store.by_anchor(anchor)
            assert row["state"] == "uncertain" and row["delivery"] == "uncertain"
            async with (
                GatewayClient(bcfg.gateway_port, bcfg.gateway_token_env, V08_ENV) as gw_client,
                AlmaBridge(bcfg, gw_client, restarted_store, token),
                aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as http,
            ):
                async with http.post(
                    f"http://127.0.0.1:{bport}/v1/alma/replies",
                    headers={"Authorization": "Bearer " + token},
                    json={
                        "anchor": anchor,
                        "chatId": "private:20002:sess-crash",
                        "kind": "private",
                        "account": "alma",
                        "text": "retry after crash",
                    },
                ) as res:
                    assert res.status == 409
        assert peer.sends == []


async def test_plugin_reconnect_duplicate_anchor_dispose_and_disabled(tmp_path, unused_tcp_port_factory):
    script = tmp_path / "alma_host.mjs"
    script.write_text(_NODE_HOST_MJS, encoding="utf-8")
    staged_main = stage_alma_plugin(tmp_path / "staged_alma_plugin")

    # 1) Disabled staged plugin never connects or registers channel.
    disabled_host = NodeAlmaHost(
        script,
        staged_main,
        {"enabled": False, "bridgePort": unused_tcp_port_factory()},
        clean_node_env(),
    )
    await disabled_host.start()
    assert disabled_host.activate_error is None
    assert not any(ev.get("type") == "registered" for ev in disabled_host.events)
    await disabled_host.dispose()
    await disabled_host.stop()

    # 2) Duplicate anchor on stream does NOT call receive() twice; stream drop triggers reconnect; dispose cleans up.
    duplicate_anchor = "obfa_" + "a" * 32
    streams = 0
    handoffs = []

    async def fake_bridge(request):
        nonlocal streams
        assert request.headers["Authorization"] == "Bearer " + V08_ENV["DEMO_ALMA_BRIDGE"]
        if request.path == "/v1/alma/capabilities":
            return web.json_response(
                {
                    "version": 1,
                    "channel": "onebot-fleet",
                    "account": "alma",
                    "format": "text",
                    "attachments": False,
                    "proactive": False,
                }
            )
        if request.path == "/v1/alma/handoffs":
            handoffs.append(await request.json())
            return web.json_response(
                {"anchor": handoffs[-1]["anchor"], "handoff": "queued", "state": "handed_off"}
            )
        if request.path == "/v1/alma/events":
            streams += 1
            resp = web.StreamResponse(status=200, headers={"Content-Type": "application/x-ndjson"})
            await resp.prepare(request)
            await resp.write(b'{"type":"ready","account":"alma"}\n')
            frame = {
                "type": "message",
                "anchor": duplicate_anchor if streams == 1 else "obfa_" + "b" * 32,
                "chatId": "private:20002:abcd1234",
                "kind": "private",
                "account": "alma",
                "sender": "20002",
                "text": "dup" if streams == 1 else "after reconnect",
                "mentioned": False,
                "timestamp": 1700000600,
                "expiresAt": time.time() + 120,
            }
            line = (json.dumps(frame) + "\n").encode("utf-8")
            await resp.write(line)
            if streams == 1:
                await resp.write(line)
                await asyncio.sleep(0.1)
                await resp.write_eof()
                return resp
            await asyncio.sleep(10)
            return resp
        return web.Response(status=404)

    fport = unused_tcp_port_factory()
    fapp = web.Application()
    fapp.router.add_route("*", "/{tail:.*}", fake_bridge)
    frunner = web.AppRunner(fapp, access_log=None)
    await frunner.setup()
    await web.TCPSite(frunner, "127.0.0.1", fport).start()
    try:
        host = NodeAlmaHost(
            script,
            staged_main,
            {
                "enabled": True,
                "bridgePort": fport,
                "tokenEnv": "DEMO_ALMA_BRIDGE",
                "account": "alma",
                "retryInitialMs": 40,
                "retryMaxMs": 100,
            },
            clean_node_env(V08_ENV["DEMO_ALMA_BRIDGE"]),
        )
        await host.start()
        try:
            await until(lambda: len(host.received) == 2)
            assert [m["id"] for m in host.received] == [duplicate_anchor, "obfa_" + "b" * 32]
            assert len(handoffs) == 2
            disposed = await host.dispose()
            assert disposed["registrationDisposed"] is True
            after_dispose = await host.send(
                {
                    "replyTo": "obfa_" + "b" * 32,
                    "chatId": "private:20002:abcd1234",
                    "kind": "private",
                    "account": "alma",
                    "text": "after dispose",
                }
            )
            assert after_dispose["ok"] is False and after_dispose["error"] == "channel_disposed"
        finally:
            await host.stop()
    finally:
        await frunner.cleanup()


def test_capabilities_concurrency_validation(tmp_path):
    cfg = AlmaBridgeConfig.from_mapping(bridge_settings(tmp_path, 18792, 18793, concurrency=2))
    base = {
        "app": "alma",
        "permissions": ["subscribe", "reply", "report"],
        "visible_fields": ["text", "user_id", "chat_type", "chat_id", "mentioned_bots"],
    }
    cfg.check_capabilities({**base, "concurrency": 1})
    cfg.check_capabilities({**base, "concurrency": 2})
    for bad in (None, True, False, 0, -1, 3, "2", 1.5):
        caps = base if bad is None else {**base, "concurrency": bad}
        with pytest.raises(ValueError):
            cfg.check_capabilities(caps)


async def test_plaintext_bridge_token_setting_is_rejected(tmp_path, unused_tcp_port_factory):
    script = tmp_path / "alma_host.mjs"
    script.write_text(_NODE_HOST_MJS, encoding="utf-8")
    staged_main = stage_alma_plugin(tmp_path / "staged_alma_plugin")
    for enabled in (False, True):
        host = NodeAlmaHost(
            script,
            staged_main,
            {
                "enabled": enabled,
                "bridgePort": unused_tcp_port_factory(),
                "bridgeToken": V08_ENV["DEMO_ALMA_BRIDGE"],
            },
            clean_node_env(V08_ENV["DEMO_ALMA_BRIDGE"]),
        )
        await host.start()
        try:
            assert host.activate_error is not None
            assert "bridgeToken" in host.activate_error
            assert V08_ENV["DEMO_ALMA_BRIDGE"] not in host.activate_error
            assert not any(ev.get("type") == "registered" for ev in host.events)
        finally:
            await host.stop()


async def test_events_lifecycle_concurrent_409_prepare_reset_and_cleanup_gate(
    tmp_path, unused_tcp_port_factory, monkeypatch
):
    from types import SimpleNamespace

    from onebot_fleet import alma_bridge as bridge_mod

    # Part A: concurrent subscribe during capabilities() gets 409; prepare() reset releases slot without write_eof.
    cap_entered = asyncio.Event()
    cap_release = asyncio.Event()
    prepared_reqs: list[object] = []
    eof_calls = 0

    class MockPrepareResetResponse:
        def __init__(self, **_kw):
            pass

        async def prepare(self, req):
            prepared_reqs.append(req)
            raise ConnectionResetError("closed before response")

        async def write_eof(self):
            nonlocal eof_calls
            eof_calls += 1

    class CapProtocol:
        async def capabilities(self):
            cap_entered.set()
            await cap_release.wait()
            return {}

    b = AlmaBridge(
        SimpleNamespace(check_capabilities=lambda _caps: None, account="alma"),
        CapProtocol(),
        SimpleNamespace(interrupt_pushed=lambda: []),
        V08_ENV["DEMO_ALMA_BRIDGE"],
    )
    b._running = True
    monkeypatch.setattr(bridge_mod.web, "StreamResponse", MockPrepareResetResponse)
    first = asyncio.create_task(b._events("first"))
    await asyncio.wait_for(cap_entered.wait(), timeout=2)
    second = asyncio.create_task(b._events("second"))
    await asyncio.sleep(0)
    assert second.done() and getattr(second.exception(), "status", None) == 409
    cap_release.set()
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert isinstance(results[0], ConnectionResetError)
    assert not b._stream_active and b._stream_task is None
    assert prepared_reqs == ["first"] and eof_calls == 0

    # Part B: slot stays held until _cleanup_pushed() completes; after cleanup, reconnect & disconnect succeed.
    monkeypatch.undo()
    async with running_v08_gateway(tmp_path, unused_tcp_port_factory) as (core, _):
        bport = unused_tcp_port_factory()
        bcfg = AlmaBridgeConfig.from_mapping(bridge_settings(tmp_path, core.config.port, bport))
        token = bcfg.bridge_token(V08_ENV)
        base = f"http://127.0.0.1:{bport}"
        auth = {"Authorization": "Bearer " + token}
        cleanup_entered = asyncio.Event()
        cleanup_release = asyncio.Event()
        block_once = True

        with AlmaBridgeStore(bcfg.state_path) as store:
            async with (
                GatewayClient(bcfg.gateway_port, bcfg.gateway_token_env, V08_ENV) as gw_client,
                AlmaBridge(bcfg, gw_client, store, token) as bridge,
                aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as http,
            ):
                orig_cleanup = bridge._cleanup_pushed

                async def gated_cleanup():
                    nonlocal block_once
                    if block_once:
                        block_once = False
                        cleanup_entered.set()
                        await cleanup_release.wait()
                    await orig_cleanup()

                bridge._cleanup_pushed = gated_cleanup

                async with http.get(base + "/v1/alma/events", headers=auth) as stream1:
                    assert stream1.status == 200
                    assert json.loads((await stream1.content.readline()).decode("utf-8"))["type"] == "ready"
                await asyncio.wait_for(cleanup_entered.wait(), timeout=3)
                # While old stream cleanup is still running, reconnect must receive 409.
                async with http.get(base + "/v1/alma/events", headers=auth) as rejected:
                    assert rejected.status == 409
                cleanup_release.set()
                await until(lambda: not bridge._stream_active and bridge._stream_task is None)
                # Once cleanup finished, normal reconnect and disconnect succeed cleanly.
                async with http.get(base + "/v1/alma/events", headers=auth) as stream2:
                    assert stream2.status == 200
                    assert json.loads((await stream2.content.readline()).decode("utf-8"))["type"] == "ready"
                await until(lambda: not bridge._stream_active and bridge._stream_task is None)


async def test_reply_cross_store_409_conflict_marks_uncertain_never_200_sent(
    tmp_path, unused_tcp_port_factory
):
    async with running_alma_stack(tmp_path, unused_tcp_port_factory) as (core, peer, bridge, store, host):
        orig_reply = bridge.client.reply
        orig_delivery = bridge.client.delivery

        # Case 1: cross-store 409 where Gateway delivery lookup returns an existing sent record -> uncertain (502), never 200 sent.
        async def conflict_409(event_id, text, key=None):
            raise GatewayError(409)

        async def existing_sent(event_id, key=None):
            return {
                "task_id": event_id,
                "reply_id": key or reply_id(event_id),
                "status": "sent",
                "message_id": "999",
            }

        bridge.client.reply = conflict_409
        bridge.client.delivery = existing_sent

        await peer.emit("desync msg", bot="10001", group=False, user=20002, ts=1700000700)
        await until(lambda: len(host.received) == 1)
        msg1 = host.received[0]
        await until(lambda: (row := store.by_anchor(msg1["id"])) is not None and row["handoff"] == "queued")
        res1 = await host.send(
            {
                "replyTo": msg1["id"],
                "chatId": msg1["chatId"],
                "kind": "private",
                "account": "alma",
                "text": "conflicting text",
            }
        )
        assert res1["ok"] is False
        row1 = store.by_anchor(msg1["id"])
        assert row1["delivery"] == "uncertain" and row1["state"] == "uncertain"
        assert row1["message_id"] is None
        assert peer.sends == []

        # Case 2: 403 rejection where delivery lookup proves 404 absence -> failed (use distinct group session).
        async def reject_403(event_id, text, key=None):
            raise GatewayError(403)

        async def missing_404(event_id, key=None):
            raise GatewayError(404)

        bridge.client.reply = reject_403
        bridge.client.delivery = missing_404

        await peer.emit("rejected msg", bot="10001", group=True, user=20001, at=True, ts=1700000701)
        await until(lambda: len(host.received) == 2)
        msg2 = host.received[1]
        await until(lambda: (row := store.by_anchor(msg2["id"])) is not None and row["handoff"] == "queued")
        res2 = await host.send(
            {
                "replyTo": msg2["id"],
                "chatId": msg2["chatId"],
                "kind": "group",
                "account": "alma",
                "text": "denied reply",
            }
        )
        assert res2["ok"] is False
        row2 = store.by_anchor(msg2["id"])
        assert row2["delivery"] == "failed" and row2["state"] == "failed"
        bridge.client.reply = orig_reply
        bridge.client.delivery = orig_delivery


async def test_reply_cancelled_after_begin_delivery_marks_uncertain(tmp_path, unused_tcp_port_factory):
    async with running_v08_gateway(tmp_path, unused_tcp_port_factory) as (core, _):
        bport = unused_tcp_port_factory()
        bcfg = AlmaBridgeConfig.from_mapping(bridge_settings(tmp_path, core.config.port, bport))
        token = bcfg.bridge_token(V08_ENV)
        anchor = "obfa_" + "c" * 32
        expires = time.time() + 180
        reply_entered = asyncio.Event()

        class FakeClient:
            async def task(self, event_id):
                return {"task_id": event_id, "event_id": event_id, "status": "running", "expires_at": expires}

            async def status(self, event_id, status, result=None):
                return {"task_id": event_id, "event_id": event_id, "status": status}

            async def reply(self, event_id, text, key=None):
                reply_entered.set()
                await asyncio.Future()

        class FakeRequest:
            content_type = "application/json"

            async def read(self):
                return json.dumps(
                    {
                        "anchor": anchor,
                        "chatId": "private:20002:sess-cancel",
                        "kind": "private",
                        "account": "alma",
                        "text": "in flight",
                    }
                ).encode("utf-8")

        with AlmaBridgeStore(bcfg.state_path) as store:
            store.claim(
                "alma",
                {"event_id": "evt-cancel", "session_id": "sess-cancel", "expires_at": expires},
                anchor=anchor,
                chat_id="private:20002:sess-cancel",
                kind="private",
                sender="20002",
                account="alma",
            )
            store.record_handoff(anchor, "queued")
            bridge = AlmaBridge(bcfg, FakeClient(), store, token)
            task = asyncio.create_task(bridge._reply(FakeRequest()))
            await asyncio.wait_for(reply_entered.wait(), timeout=3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            row = store.by_anchor(anchor)
            assert row["delivery"] == "uncertain" and row["state"] == "uncertain"
