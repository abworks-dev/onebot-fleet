"""Native platform policy and event integration; only temporary state and API doubles."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_astrbot import config

from onebot_fleet.protocol import Incoming

pytest_plugins = ("test_astrbot",)


def private_config(tmp_path):
    value = config(tmp_path)
    value["fleet"]["allowed_groups"] = []
    value["private_reply"] = {
        "enabled": True,
        "operator_id": "20001",
        "physical_account": "10001",
    }
    return value


def make_private(host, tmp_path, value=None):
    return host.bridge.OneBotFleetPlatform(
        value or private_config(tmp_path),
        {},
        asyncio.Queue(),
        capability=lambda: True,
    )


@pytest.mark.parametrize("bad", ["groups", "users", "publisher", "relative", "account", "unknown", "boolean"])
def test_private_policy_fail_closed(host, tmp_path, bad):
    value = private_config(tmp_path)
    if bad == "groups":
        value["fleet"]["allowed_groups"] = ["30001"]
    elif bad == "users":
        value["fleet"]["allowed_users"].append("20002")
    elif bad == "publisher":
        value["fleet"]["publisher"] = {"enabled": True}
    elif bad == "relative":
        value["fleet"]["state_path"] = "new-pool.sqlite3"
    elif bad == "account":
        value["private_reply"]["physical_account"] = "10002"
    elif bad == "unknown":
        value["private_reply"]["fallback"] = True
    else:
        value["private_reply"]["enabled"] = 1
    with pytest.raises(host.bridge.FleetDeliveryError):
        make_private(host, tmp_path, value)


@pytest.mark.parametrize("flag", [False, True])
def test_new_conversation_policy_roundtrip(host, tmp_path, flag):
    old = make_private(host, tmp_path)
    assert old._private_scope.allow_new_conversation is False
    value = private_config(tmp_path)
    value["private_reply"]["allow_new_conversation"] = flag
    assert make_private(host, tmp_path, value)._private_scope.allow_new_conversation is flag


@pytest.mark.parametrize("flag", [0, 1, "false", "true", None, [], {}])
@pytest.mark.parametrize("enabled", [False, True])
def test_new_conversation_policy_requires_bool(host, tmp_path, flag, enabled):
    value = private_config(tmp_path)
    value["private_reply"].update(enabled=enabled, allow_new_conversation=flag)
    with pytest.raises(host.bridge.FleetDeliveryError):
        make_private(host, tmp_path, value)


@pytest.mark.asyncio
async def test_private_missing_tokens_or_pool_never_initializes(host, tmp_path, monkeypatch):
    platform = make_private(host, tmp_path)
    factory = Mock()
    monkeypatch.setattr(host.bridge, "PrivateReplyCore", factory)
    monkeypatch.delenv("FLEET_A", raising=False)
    with pytest.raises(host.bridge.FleetDeliveryError):
        await platform.run()
    factory.assert_not_called()
    assert not (tmp_path / "fleet.sqlite3").exists()
    monkeypatch.setenv("FLEET_A", "synthetic-only")
    platform = make_private(host, tmp_path)
    with pytest.raises(host.bridge.FleetDeliveryError):
        await platform.run()
    factory.assert_not_called()
    assert not (tmp_path / "fleet.sqlite3").exists()


@pytest.mark.asyncio
async def test_private_ingress_event_seals_identity_and_queue_failure_revokes(host, tmp_path):
    platform = make_private(host, tmp_path)
    core = object.__new__(host.bridge.PrivateReplyCore)
    core.bind_event = Mock()
    core.forget_event = Mock()
    platform._core = core
    item = Incoming("42", "durable", "20001", "20001", "private", "hi", "10001", 100, "onebot-fleet", ())
    await platform._on_incoming(item)
    event = platform._event_queue.get_nowait()
    core.bind_event.assert_called_once_with(item, event)
    assert type(event) is host.bridge.PrivateFleetMessageEvent
    event.session_id = event.message_obj.session_id  # Native property omitted by the API double.
    source = platform._private_event_source(event)
    assert source.physical_account == "10001" and source.anchor == "durable"
    assert event.message_obj.raw_message == {
        "platform": "onebot_fleet",
        "message_id": "durable",
    }
    assert event._execution_active is False
    convenience = platform.create_event(event.message_obj)
    assert convenience._fleet_anchor is None and convenience._fleet_physical is None
    core.bind_event.reset_mock()
    platform._event_queue = asyncio.Queue(maxsize=1)
    platform._event_queue.put_nowait(object())
    with pytest.raises(host.bridge.FleetDeliveryError):
        await platform._on_incoming(item)
    core.forget_event.assert_called_once()


@pytest.mark.asyncio
async def test_private_request_hook_clears_shared_tools_not_model_or_persona(host, tmp_path, monkeypatch):
    import importlib

    plugin_module = importlib.import_module("astrbot_plugin_onebot_fleet.main")
    platform = make_private(host, tmp_path)
    message = host.Message()
    message.type = host.MessageType.FRIEND_MESSAGE
    message.session_id = "20001"
    message.message_str = "hi"
    event = platform.create_event(message)
    event.require_private_execution = Mock()
    tools = SimpleNamespace(tools=[object()])
    request = SimpleNamespace(func_tool=tools, system_prompt="chosen persona", model="chosen model")
    plugin = plugin_module.OneBotFleetPlugin(SimpleNamespace())
    await plugin.private_text_request(event, request)
    assert request.func_tool is None and tools.tools == []
    assert request.system_prompt == "chosen persona" and request.model == "chosen model"
    other = SimpleNamespace(func_tool=tools)
    await plugin.private_text_request(object(), other)
    assert other.func_tool is tools


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "flag,text,denied", [(True, "/new", True), (False, "/new", False), (True, "hi", False)]
)
async def test_exact_opted_in_new_never_falls_back_to_model(host, tmp_path, flag, text, denied):
    import importlib

    plugin_module = importlib.import_module("astrbot_plugin_onebot_fleet.main")
    value = private_config(tmp_path)
    value["private_reply"]["allow_new_conversation"] = flag
    platform = make_private(host, tmp_path, value)
    message = host.Message()
    message.type = host.MessageType.FRIEND_MESSAGE
    message.session_id = "20001"
    message.message_str = text
    event = platform.create_event(message)
    event.require_private_execution = Mock()
    request = SimpleNamespace(func_tool=None, model="unchanged", system_prompt="unchanged")
    plugin = plugin_module.OneBotFleetPlugin(SimpleNamespace())
    model = Mock()
    if denied:
        with pytest.raises(host.bridge.FleetDeliveryError, match="native_new_conversation_required"):
            await plugin.private_text_request(event, request)
            model(request)
        assert event._force_stopped and event._result is None
        assert event._fleet_terminal.code == "native_new_conversation_required"
        model.assert_not_called()
    else:
        await plugin.private_text_request(event, request)
        assert not event._force_stopped
    event.require_private_execution.assert_called_once()
