"""Joint v0.8 offline integration: Orca Bot + Alma sharing one GatewayCore instance.

Directly loads the paired v0.8 example files (examples/gateway-v08.json,
examples/orca-bot-v08.json, examples/alma-bridge.json) without overriding app,
token_env, routes, or visible_fields — replacing only temporary state_path,
dynamic test ports, mock OneBot ws_url, stub executable, and enabled=True.
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import suppress
from pathlib import Path

import aiohttp
from test_alma_adapter import (
    _NODE_HOST_MJS,
    V08_ENV,
    NodeAlmaHost,
    clean_node_env,
    running_v08_gateway,
    stage_alma_plugin,
)
from test_gateway_integration import until
from test_orca_bot import Fake, finished

from onebot_fleet.alma_bridge import AlmaBridge
from onebot_fleet.alma_bridge_config import AlmaBridgeConfig
from onebot_fleet.alma_bridge_store import AlmaBridgeStore
from onebot_fleet.gateway_client import GatewayClient
from onebot_fleet.gateway_config import GatewayConfig
from onebot_fleet.orca_bot import Adapter as OrcaAdapter
from onebot_fleet.orca_bot_config import OrcaConfig
from onebot_fleet.orca_bot_store import OrcaStore

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples" / ("posix" if os.name == "posix" else "")
EXAMPLE_GATEWAY_V08 = EXAMPLES / "gateway-v08.json"
EXAMPLE_ORCA_V08 = EXAMPLES / "orca-bot-v08.json"
EXAMPLE_ALMA_V08 = EXAMPLES / "alma-bridge.json"
EXAMPLE_GATEWAY_ENV_V08 = ROOT / "examples" / "gateway-v08.env.example"
EXAMPLE_ORCA_ENV_V08 = ROOT / "examples" / "orca-bot-v08.env.example"
EXAMPLE_ALMA_ENV_V08 = ROOT / "examples" / "alma-bridge.env.example"


def _env_names(path: Path) -> set[str]:
    names = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, sep, value = stripped.partition("=")
        assert sep == "=" and value == "", f"env example must contain empty names only: {line!r}"
        names.add(key)
    return names


def test_v08_example_trio_matches_out_of_the_box():
    gw_cfg = GatewayConfig.load(EXAMPLE_GATEWAY_V08)
    orca_cfg = OrcaConfig.load(EXAMPLE_ORCA_V08)
    alma_cfg = AlmaBridgeConfig.load(EXAMPLE_ALMA_V08)

    # Adapters stay disabled by default and match the v0.8 gateway port/app/env references out of the box.
    assert orca_cfg.enabled is False and alma_cfg.enabled is False
    assert gw_cfg.port == orca_cfg.port == alma_cfg.gateway_port == 18792
    assert alma_cfg.bridge_port != gw_cfg.port

    orca_app = gw_cfg.apps[orca_cfg.app]
    alma_app = gw_cfg.apps[alma_cfg.app]
    assert orca_app.token_env == orca_cfg.token_env
    assert alma_app.token_env == alma_cfg.gateway_token_env
    assert alma_cfg.bridge_token_env not in {a.token_env for a in gw_cfg.apps.values()}

    # Capability contracts match visible_fields and permissions without any manual edits.
    orca_cfg.check_capabilities(
        {
            "app": orca_app.id,
            "permissions": sorted(orca_app.permissions),
            "visible_fields": sorted(orca_app.visible_fields),
        }
    )
    alma_cfg.check_capabilities(
        {
            "app": alma_app.id,
            "permissions": sorted(alma_app.permissions),
            "visible_fields": sorted(alma_app.visible_fields),
            "concurrency": alma_app.concurrency,
        }
    )

    # Route scopes match gateway-v08.json routes for each app exactly.
    gw_orca_routes = {
        (r.project, r.role, r.group, frozenset(r.users)) for r in gw_cfg.routes if r.app == orca_cfg.app
    }
    gw_alma_routes = {
        (r.project, r.role, r.group, frozenset(r.users)) for r in gw_cfg.routes if r.app == alma_cfg.app
    }
    assert {(r.project, r.role, r.group, r.users) for r in orca_cfg.routes} == gw_orca_routes
    assert {(r.project, r.role, r.group, r.users) for r in alma_cfg.routes} == gw_alma_routes

    # .env.example files declare only empty variable names and agree across all three files.
    gw_envs = _env_names(EXAMPLE_GATEWAY_ENV_V08)
    orca_envs = _env_names(EXAMPLE_ORCA_ENV_V08)
    alma_envs = _env_names(EXAMPLE_ALMA_ENV_V08)
    assert orca_envs == {orca_cfg.token_env}
    assert alma_envs == {alma_cfg.gateway_token_env, alma_cfg.bridge_token_env}
    assert orca_cfg.token_env in gw_envs and alma_cfg.gateway_token_env in gw_envs
    assert alma_cfg.bridge_token_env not in gw_envs


async def test_orca_and_alma_coexist_isolated_on_same_gateway(tmp_path, unused_tcp_port_factory):
    script = tmp_path / "alma_host.mjs"
    script.write_text(_NODE_HOST_MJS, encoding="utf-8")
    staged_main = stage_alma_plugin(tmp_path / "staged_alma_plugin")

    async with running_v08_gateway(tmp_path, unused_tcp_port_factory) as (core, peer):
        # Load examples/orca-bot-v08.json directly; replace ONLY runtime path/port/executable/enabled.
        orca_raw = json.loads(EXAMPLE_ORCA_V08.read_text(encoding="utf-8"))
        orca_raw.update(
            enabled=True,
            port=core.config.port,
            state_path=str(tmp_path / "orca-bot.sqlite3"),
            executable=str(tmp_path / "orca.exe"),
        )
        orca_cfg = OrcaConfig.from_mapping(orca_raw)
        orca_cli = Fake(orca_cfg)

        # Load examples/alma-bridge.json directly; replace ONLY runtime path/ports/enabled.
        bridge_port = unused_tcp_port_factory()
        alma_raw = json.loads(EXAMPLE_ALMA_V08.read_text(encoding="utf-8"))
        alma_raw.update(
            enabled=True,
            gateway_port=core.config.port,
            bridge_port=bridge_port,
            state_path=str(tmp_path / "alma-bridge.sqlite3"),
        )
        alma_cfg = AlmaBridgeConfig.from_mapping(alma_raw)
        bridge_token = alma_cfg.bridge_token(V08_ENV)

        with OrcaStore(orca_cfg.state_path) as orca_store, AlmaBridgeStore(alma_cfg.state_path) as alma_store:
            async with (
                GatewayClient(orca_cfg.port, orca_cfg.token_env, V08_ENV) as orca_gw,
                GatewayClient(alma_cfg.gateway_port, alma_cfg.gateway_token_env, V08_ENV) as alma_gw,
                AlmaBridge(alma_cfg, alma_gw, alma_store, bridge_token),
            ):
                # Validate live Gateway capabilities against both unmodified example configs.
                orca_cfg.check_capabilities(await orca_gw.capabilities())
                alma_cfg.check_capabilities(await alma_gw.capabilities())

                orca_adapter = OrcaAdapter(orca_cfg, orca_gw, orca_store, orca_cli)
                orca_task = asyncio.create_task(orca_adapter.run())

                alma_host = NodeAlmaHost(
                    script,
                    staged_main,
                    {
                        "enabled": True,
                        "bridgePort": bridge_port,
                        "tokenEnv": alma_cfg.bridge_token_env,
                        "account": alma_cfg.account,
                        "retryInitialMs": 50,
                        "retryMaxMs": 200,
                    },
                    clean_node_env(V08_ENV[alma_cfg.bridge_token_env]),
                )
                await alma_host.start()
                try:
                    await until(lambda: {"orca", "alma"} <= set(core._sockets))

                    # Unauthorized group message without @ must reach NEITHER adapter.
                    await peer.emit(
                        "no mention", bot="10001", group=True, user=20001, at=False, ts=1700001000
                    )

                    # A) Private user 20001 -> routed ONLY to Orca Bot (via backup bot 10002).
                    await peer.emit("hello orca", bot="10002", group=False, user=20001, ts=1700001001)
                    orca_job = await finished(orca_adapter, 1)
                    assert orca_job["state"] == "completed" and orca_job["delivery"] == "sent"
                    assert orca_job["message_id"] == "1"
                    assert len(alma_host.received) == 0
                    assert peer.sends[-1] == (
                        "10002",
                        "send_private_msg",
                        {"user_id": 20001, "message": [{"type": "text", "data": {"text": "reply"}}]},
                    )

                    # Respect FleetCore's 1s shared budget spacing across adapters.
                    await asyncio.sleep(1.05)

                    # B) Group 30001 @10001 from user 20001 -> routed ONLY to Alma JS plugin.
                    orca_send_calls_before = orca_cli.state["calls"].count("agent send")
                    await peer.emit(
                        "hello alma group", bot="10001", group=True, user=20001, at=True, ts=1700001002
                    )
                    await until(lambda: len(alma_host.received) == 1)
                    gmsg = alma_host.received[0]
                    assert (
                        gmsg["kind"] == "group"
                        and gmsg["mentioned"] is True
                        and gmsg["sender"]["id"] == "20001"
                    )
                    await until(
                        lambda: (
                            (row := alma_store.by_anchor(gmsg["id"])) is not None
                            and row["handoff"] == "queued"
                        )
                    )
                    alma_group_row = alma_store.by_anchor(gmsg["id"])
                    assert alma_group_row["session"] != orca_job["session"]
                    gsend = await alma_host.send(
                        {
                            "replyTo": gmsg["id"],
                            "chatId": gmsg["chatId"],
                            "kind": "group",
                            "account": alma_cfg.account,
                            "text": "alma group ok",
                        }
                    )
                    assert gsend["ok"] is True and gsend["result"] == {"status": "sent", "messageId": "2"}
                    assert peer.sends[-1] == (
                        "10001",
                        "send_group_msg",
                        {"group_id": 30001, "message": [{"type": "text", "data": {"text": "alma group ok"}}]},
                    )
                    assert orca_cli.state["calls"].count("agent send") == orca_send_calls_before

                    await asyncio.sleep(1.05)

                    # C) Private user 20002 -> routed ONLY to Alma JS plugin.
                    await peer.emit("hello alma dm", bot="10002", group=False, user=20002, ts=1700001003)
                    await until(lambda: len(alma_host.received) == 2)
                    pmsg = alma_host.received[1]
                    assert (
                        pmsg["kind"] == "private"
                        and pmsg["mentioned"] is False
                        and pmsg["sender"]["id"] == "20002"
                    )
                    assert pmsg["chatId"] != gmsg["chatId"]
                    await until(
                        lambda: (
                            (row := alma_store.by_anchor(pmsg["id"])) is not None
                            and row["handoff"] == "queued"
                        )
                    )
                    psend = await alma_host.send(
                        {
                            "replyTo": pmsg["id"],
                            "chatId": pmsg["chatId"],
                            "kind": "private",
                            "account": alma_cfg.account,
                            "text": "alma dm ok",
                        }
                    )
                    assert psend["ok"] is True and psend["result"] == {"status": "sent", "messageId": "3"}
                    assert peer.sends[-1] == (
                        "10002",
                        "send_private_msg",
                        {"user_id": 20002, "message": [{"type": "text", "data": {"text": "alma dm ok"}}]},
                    )
                    assert orca_cli.state["calls"].count("agent send") == orca_send_calls_before

                    # D) Cross-app permission & credential isolation checks.
                    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as http:
                        gw_url = f"http://127.0.0.1:{core.config.port}/v1/gateway"
                        async with http.get(
                            gw_url + "/capabilities",
                            headers={"Authorization": "Bearer " + V08_ENV[alma_cfg.bridge_token_env]},
                        ) as res:
                            assert res.status == 401
                        async with http.get(
                            gw_url + "/tasks/" + orca_job["event"],
                            headers={"Authorization": "Bearer " + V08_ENV[alma_cfg.gateway_token_env]},
                        ) as res:
                            assert res.status == 404
                        async with http.get(
                            gw_url + "/tasks/" + alma_group_row["event"],
                            headers={"Authorization": "Bearer " + V08_ENV[orca_cfg.token_env]},
                        ) as res:
                            assert res.status == 404

                    # E) Clean disposal & shutdown cleanup.
                    disp = await alma_host.dispose()
                    assert disp["registrationDisposed"] is True
                    await until(lambda: "alma" not in core._sockets)
                finally:
                    await alma_host.stop()
                    orca_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await orca_task
                    await until(lambda: "orca" not in core._sockets)

        with OrcaStore(orca_cfg.state_path) as check_orca, AlmaBridgeStore(alma_cfg.state_path) as check_alma:
            assert (
                check_orca.db.execute("SELECT count(*) FROM jobs WHERE state='completed'").fetchone()[0] == 1
            )
            assert (
                check_alma.db.execute("SELECT count(*) FROM events WHERE state='completed'").fetchone()[0]
                == 2
            )
