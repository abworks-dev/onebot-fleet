"""Exactly one native Star entrypoint; import-time registration is not activation."""

import sys

from astrbot.api.event import filter
from astrbot.api.star import Context, Star

from . import adapter


def _new_fallback_diagnostics(context, event):
    """Read only existing native context/loaded registry; never invoke filters."""
    try:
        core = event._fleet_platform._core
        if (
            not callable(getattr(core, "_new_diagnostics", None))
            or getattr(core, "_new_diag_anchor", None) != event._fleet_anchor
        ):
            return
        flags = dict.fromkeys(core._NEW_DIAG_FIELDS["model_fallback"], False)
        try:
            cfg = context.get_config(event.unified_msg_origin)
            prefixes = cfg["wake_prefix"]
            disabled = cfg.get("disable_builtin_commands", False)
            if (
                isinstance(prefixes, list)
                and all(type(p) is str for p in prefixes)
                and type(disabled) is bool
            ):
                first = next((p for p in prefixes if "/new".startswith(p)), None)
                flags.update(
                    config_available=True, wake_slash=first == "/", disable_builtin_commands=disabled
                )
        except Exception:
            pass
        try:
            private = event.is_private_chat()
            no_group = not bool(event.get_group_id())
            if type(private) is bool:
                flags.update(
                    native_available=True,
                    native_private=private,
                    no_group=no_group,
                    command_new=event.message_str == "new",
                )
        except Exception:
            pass
        try:
            registry = sys.modules["astrbot.core.star.star_handler"]
            command = sys.modules["astrbot.core.star.filter.command"].CommandFilter
            handlers = registry.star_handlers_registry.get_handlers_by_event_type(
                registry.EventType.AdapterMessageEvent,
                plugins_name=event.plugins_name,
            )
            builtins = [
                h
                for h in handlers
                if h.handler_name == "new_conv"
                and h.handler_module_path == "astrbot.builtin_stars.builtin_commands.main"
            ]
            equals = any(
                isinstance(f, command) and f.equals("new") is True for h in builtins for f in h.event_filters
            )
            flags.update(
                registry_available=True, builtin_new_available=bool(builtins), builtin_new_equals=equals
            )
        except Exception:
            pass
        core._new_diag_event(event, "model_fallback", **flags)
    except BaseException:
        pass  # Diagnostic context/observer failures cannot change the fallback fence.


class OneBotFleetPlugin(Star):
    def __init__(self, context: Context, config: dict | None = None) -> None:
        super().__init__(context)
        self.context = context

    @filter.on_llm_request(priority=-10000)
    async def private_text_request(self, event, request) -> None:
        """Use native persona/model/history, but no tools in acceptance mode."""
        if not isinstance(event, adapter._bridge.PrivateFleetMessageEvent):
            return
        event.require_private_execution()
        scope = event._fleet_platform._private_scope
        if scope is not None and scope.allow_new_conversation and event.message_obj.message_str == "/new":
            # Only the native builtin may handle this command. Missing/disabled
            # handlers must never turn it into model chat; _fail also stops the
            # event because native hook dispatch catches plugin exceptions.
            _new_fallback_diagnostics(self.context, event)
            raise event._fail("native_new_conversation_required")
        tools = getattr(request, "func_tool", None)
        if tools is not None:
            # Native reset_coro may already retain this per-request ToolSet.
            # Empty that same list as well as the outgoing request reference.
            if not isinstance(getattr(tools, "tools", None), list):
                raise event._fail("private_text_tools_required")
            tools.tools.clear()
        request.func_tool = None
        if getattr(request, "image_urls", None) or getattr(request, "audio_urls", None):
            raise event._fail("private_text_required")

    async def initialize(self) -> None:
        # Cold-start order: plugin initialization precedes platform initialization.
        # Disabled plugins may still be imported by AstrBot, so no import-time gate.
        adapter.activate(self)

    async def terminate(self) -> None:
        adapter.revoke(self)  # Revoke BEFORE awaiting any platform teardown.
        manager = self.context.platform_manager
        owned = [
            platform
            for platform in tuple(manager.platform_insts)
            if isinstance(platform, adapter.OneBotFleetAdapter) and platform._fleet_owner is self
        ]
        for platform in owned:
            await manager.terminate_platform(platform.meta().id)
