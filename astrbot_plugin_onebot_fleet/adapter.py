"""Plugin-local registration permits AstrBot to unregister this adapter on unload."""

from __future__ import annotations

from importlib import import_module

from astrbot.api.platform import register_platform_adapter

# A staged distribution is self-contained; a source checkout may use the
# installed canonical package. Never alter sys.path or hide an internal import
# failure in a present vendored distribution.
_vendor_name = f"{__package__}._vendor"
try:
    import_module(_vendor_name)
except ModuleNotFoundError as exc:
    if exc.name != _vendor_name:
        raise
    _bridge = import_module("onebot_fleet.astrbot")
else:
    _bridge = import_module(f"{_vendor_name}.onebot_fleet.astrbot")

# Native WebUI metadata is flat at the platform level. Objects must explicitly
# declare their children; otherwise the fallback text input shows [object Object].
FLEET_CONFIG_METADATA = {
    "private_reply": {
        "type": "object",
        "description": "私聊回复",
        "items": {
            "enabled": {"type": "bool", "description": "开启受限私聊回复", "default": False},
            "allow_new_conversation": {
                "type": "bool",
                "description": "仅允许精确 /new 新建会话",
                "default": False,
                "hint": "默认关闭；仅既有私聊白名单与固定回复账号可用，不开放其他指令。原生 /new 保留旧历史与人格。",
            },
            "operator_id": {"type": "string", "description": "允许私聊的用户QQ号", "default": ""},
            "physical_account": {
                "type": "string",
                "description": "固定回复QQ号",
                "default": "",
                "hint": "必须与下方账号列表中的QQ号一致；只由该账号回复，不切换到其他账号。",
            },
        },
    },
    "fleet": {
        "type": "object",
        "description": "号池配置",
        "items": {
            "logical_id": {
                "type": "string",
                "description": "号池逻辑标识",
                "default": "onebot-fleet",
                "hint": "接管已有号池时保持原标识，不要重置。",
            },
            "state_path": {
                "type": "string",
                "description": "原号池状态数据库路径",
                "default": "data/plugin_data/astrbot_plugin_onebot_fleet/fleet.sqlite3",
                "hint": "必须保留原数据库路径；不要新建、替换或清空历史状态。",
            },
            "accounts": {
                "type": "template_list",
                "description": "账号列表",
                "default": [],
                "templates": {
                    "account": {
                        "name": "OneBot WebSocket 账号",
                        "items": {
                            "id": {"type": "string", "description": "账号QQ号", "default": ""},
                            "ws_url": {"type": "string", "description": "正向 WebSocket 地址", "default": ""},
                            "token_env": {
                                "type": "string",
                                "description": "通讯Token环境变量名",
                                "default": "",
                                "hint": "这里只填写变量名，不填写真实Token；密钥由本机启动入口提供。",
                            },
                            "priority": {"type": "int", "description": "原账号优先级", "default": 0},
                        },
                    }
                },
            },
            "publisher": {
                "type": "object",
                "description": "主动发布",
                "hint": "本次私聊验收必须保持关闭。",
                "items": {"enabled": {"type": "bool", "description": "开启主动发布", "default": False}},
            },
            "allowed_users": {"type": "list", "description": "允许的用户QQ号（白名单）", "default": []},
            "allowed_groups": {"type": "list", "description": "允许的群号（本次留空）", "default": []},
            "require_mention": {"type": "bool", "description": "群聊时需要@机器人", "default": True},
        },
    },
}


def _runtime_config(value):
    """Copy native structured values and remove only the known UI-only marker."""

    def copy_structured(item):
        if isinstance(item, dict):
            return {key: copy_structured(child) for key, child in item.items()}
        if isinstance(item, list):
            return [copy_structured(child) for child in item]
        return item

    config = copy_structured(value)
    policy = config.get("private_reply") if isinstance(config, dict) else None
    if (
        isinstance(policy, dict)
        and policy.get("enabled") is False
        and (
            policy == {"enabled": False, "operator_id": "", "physical_account": ""}
            or (
                type(policy.get("allow_new_conversation")) is bool
                and policy
                == {
                    "enabled": False,
                    "operator_id": "",
                    "physical_account": "",
                    "allow_new_conversation": False,
                }
            )
        )
    ):
        # The native form needs child defaults; the disabled runtime policy is
        # deliberately stricter. Do not discard nonempty policy values.
        config["private_reply"] = {"enabled": False}
    if isinstance(config, dict) and isinstance(config.get("fleet"), dict):
        accounts = config["fleet"].get("accounts")
        if isinstance(accounts, list):
            for account in accounts:
                if isinstance(account, dict) and "__template_key" in account:
                    if account["__template_key"] != "account":
                        raise ValueError("unknown native account template")
                    del account["__template_key"]
    return config


_active_owner: object | None = None


def activate(owner: object) -> None:
    global _active_owner
    if _active_owner is not None and _active_owner is not owner:
        raise _bridge.FleetDeliveryError("plugin_already_active")
    _active_owner = owner


def revoke(owner: object) -> None:
    global _active_owner
    if _active_owner is owner:
        _active_owner = None


@register_platform_adapter(
    "onebot_fleet",
    "OneBot Fleet conservative text replies (restart required)",
    default_config_tmpl={
        "id": "onebot-fleet",
        "type": "onebot_fleet",
        "enable": False,
        "private_reply": {
            "enabled": False,
            "operator_id": "",
            "physical_account": "",
            "allow_new_conversation": False,
        },
        "fleet": {
            "logical_id": "onebot-fleet",
            "state_path": "data/plugin_data/astrbot_plugin_onebot_fleet/fleet.sqlite3",
            "accounts": [],
            "publisher": {"enabled": False},
            "allowed_users": [],
            "allowed_groups": [],
            "require_mention": True,
        },
    },
    adapter_display_name="OneBot Fleet",
    config_metadata=FLEET_CONFIG_METADATA,
    support_streaming_message=False,
)
class OneBotFleetAdapter(_bridge.OneBotFleetPlatform):
    def __init__(self, platform_config: dict, platform_settings: dict, event_queue) -> None:
        owner = _active_owner
        self._fleet_owner = owner
        super().__init__(
            _runtime_config(platform_config),
            platform_settings,
            event_queue,
            capability=lambda: owner is not None and _active_owner is owner,
        )
