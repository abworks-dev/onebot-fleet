import argparse
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from onebot_fleet import gateway
from onebot_fleet.gateway_config import GatewayConfig
from onebot_fleet.protocol import Incoming

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "gateway.json"


@pytest.fixture
def policy(tmp_path):
    raw = json.loads(EXAMPLE.read_text(encoding="utf8"))
    raw["fleet"]["state_path"] = str(tmp_path / "state.sqlite3")
    return raw


def test_invalid_policy_and_redaction(policy, tmp_path):
    for section, key, bad in [
        (policy, "host", "0.0.0.0"),
        (policy, "port", True),
        (policy, "token", "sentinel"),
        (policy["fleet"], "state_path", "relative"),
        (policy["fleet"], "publisher", {"enabled": True}),
        (policy["fleet"]["accounts"][0], "ws_url", "ws://example.com:8000"),
        (policy["apps"][0], "visible_fields", ["secret"]),
        (policy["apps"][0], "token_env", "bad value"),
        (policy["apps"][0], "permissions", ["reply", "notify"]),
        (policy["apps"][0], "reply_limit", 0),
        (policy["apps"][2], "notify_targets", {"a": "obf:demo:private:666"}),
        (policy["routes"][1], "group", "9999"),
        (policy["routes"][1], "users", ["9999"]),
        (policy["routes"][1], "mention", "9999"),
        (policy["routes"][0], "priority", False),
    ]:
        old = section.copy()
        section[key] = bad
        with pytest.raises(ValueError, match="invalid gateway configuration"):
            GatewayConfig.from_mapping(policy)
        section.clear()
        section.update(old)
    path = tmp_path / "bad.json"
    path.write_text('{"token":"sentinel","token":"sentinel"}', encoding="utf8")
    with pytest.raises(ValueError) as exc:
        GatewayConfig.load(path)
    assert "sentinel" not in str(exc.value)
    cfg = GatewayConfig.from_mapping(policy)
    env = {s["token_env"]: str(i) * 32 for i, s in enumerate(policy["apps"] + policy["fleet"]["accounts"])}
    for value in ["", env["DEMO_TEAM"], env["DEMO_PRIMARY"], "x" * 31, " " * 32]:
        with pytest.raises(ValueError):
            cfg.credentials(dict(env, DEMO_DESK=value))
    assert cfg.credentials(env) == env


@pytest.mark.parametrize(
    "suffix",
    [
        "\x00hidden",
        "\nfile",
        "\x7f",
        "\x85file",
        " ",
        ".",
        ". /state",
        " /state",
        ".\\state",
        "/./state",
        "/../state",
        "/",
        ":stream",
        "/D:/file",
        "/nul.db",
        "/COM1/file",
        *'<>|"?*',
    ],
)
def test_state_path_rejected_before_database_access(policy, suffix, monkeypatch, capsys):
    raw = policy["fleet"]["state_path"] + suffix
    policy["fleet"]["state_path"] = raw
    with pytest.raises(ValueError, match="^invalid gateway configuration$"):
        GatewayConfig.from_mapping(policy)
    monkeypatch.setattr(gateway.GatewayStore, "status", lambda _: pytest.fail("unexpected database access"))
    parser = argparse.ArgumentParser()
    gateway.configure(parser)
    with pytest.raises(SystemExit) as exc:
        gateway.run(parser.parse_args(["status", "--state", raw]), parser)
    assert exc.value.code == 2
    assert raw not in capsys.readouterr().err


def test_state_path_json_redaction(policy, tmp_path):
    config = tmp_path / "gateway.json"
    for raw in [" " + policy["fleet"]["state_path"], policy["fleet"]["state_path"] + "\x00sentinel"]:
        policy["fleet"]["state_path"] = raw
        config.write_text(json.dumps(policy), encoding="utf8")
        with pytest.raises(ValueError, match="^cannot load gateway configuration$"):
            GatewayConfig.load(config)
    assert list(tmp_path.iterdir()) == [config]


def test_routing_mentions_priority_and_sessions(policy):
    msg = Incoming("1", "key", "20001", "30001", "group", "/help ticket", "10002", 123, "demo", ("10001",))
    cfg = GatewayConfig.from_mapping(policy)
    route = cfg.match(msg)
    assert route.app == "team"
    for change in [
        {"user_id": "22222"},
        {"text": "abc"},
        {"mentioned_bots": ()},
        {"mentioned_bots": ("10002",)},
        {"chat_id": "33333"},
    ]:
        assert cfg.match(replace(msg, **change)) is None
    other = replace(msg, user_id="20002")
    assert route.session_id(msg) == route.session_id(other)
    for change in [{"app": "desk"}, {"project": "other"}, {"role": "other"}]:
        assert replace(route, **change).session_id(msg) != route.session_id(msg)
    assert route.session_id(replace(msg, logical_id="b")) != route.session_id(msg)
    per_user = replace(route, session="per_user")
    assert per_user.session_id(msg) != per_user.session_id(other)
    policy["routes"].append(dict(policy["routes"][1], app="desk"))
    assert GatewayConfig.from_mapping(policy).match(msg) is None
    policy["routes"][-1]["priority"] = 5
    assert GatewayConfig.from_mapping(policy).match(msg).app == "desk"


def test_toml_and_all_cli_paths_are_offline(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        f"""port=18792
routes=[]
[[apps]]
id="client"
token_env="SYNTHETIC_APP"
permissions=["subscribe"]
[fleet]
state_path='{tmp_path / "state.sqlite3"}'
[[fleet.accounts]]
id="10001"
ws_url="ws://127.0.0.1:19000"
token_env="SYNTHETIC_BOT"
""",
        encoding="utf8",
    )
    assert GatewayConfig.load(path).apps["client"].visible_fields == frozenset()
    for module in ["onebot_fleet.gateway", "onebot_fleet.cli", "hermes_onebot_fleet.cli"]:
        argv = [sys.executable, "-B", "-m", module]
        if module.endswith("cli"):
            argv.append("gateway")
        env = dict(os.environ, SYNTHETIC_APP="a" * 32, SYNTHETIC_BOT="b" * 32)
        result = subprocess.run(
            [*argv, "validate", "--config", str(path)], capture_output=True, text=True, env=env, timeout=15
        )
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {"valid": True, "applications": 1, "routes": 0}
        assert env["SYNTHETIC_APP"] not in result.stdout + result.stderr
    assert list(tmp_path.iterdir()) == [path]
