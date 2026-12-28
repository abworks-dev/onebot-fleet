"""Conservative AstrBot platform bridge; importing this module opens no runtime state.

Only native plain-text replies are supported. A successful AstrBot send means an
acknowledged FleetCore receipt, never merely a queued or attempted operation.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astrbot.api.event import MessageChain
from astrbot.api.message_components import Plain
from astrbot.api.platform import (
    AstrBotMessage,
    AstrMessageEvent,
    MessageMember,
    MessageType,
    Platform,
    PlatformMetadata,
)
from astrbot.core.platform.astr_message_event import current_message_event

from .config import Settings
from .core import FleetCore, target
from .private_reply import (
    EventSource,
    NativePrivateExecutionMixin,
    PrivateReplyCore,
    PrivateReplyScope,
)


class FleetDeliveryError(RuntimeError):
    """A terminal native reply failure; messages never contain upstream secrets."""

    def __init__(self, code: str = "delivery_not_confirmed") -> None:
        self.code = code
        super().__init__(f"onebot_fleet: {code}")


@dataclass(frozen=True)
class FleetReceipt:
    content_hash: str
    success: bool
    message_id: str | None = None
    error: str | None = None


def _plain_text(message: MessageChain) -> str:
    chain = getattr(message, "chain", None)
    if not isinstance(chain, list) or not chain:
        raise FleetDeliveryError("plain_text_required")
    # Do not use get_plain_text(): it silently discards unsupported media.
    if any(type(component) is not Plain or not isinstance(component.text, str) for component in chain):
        raise FleetDeliveryError("unsupported_component")
    text = "".join(component.text for component in chain)
    if not text or len(text) > 4000:
        raise FleetDeliveryError("invalid_text_length")
    return text


class FleetMessageEvent(AstrMessageEvent):
    def __init__(
        self, platform: OneBotFleetPlatform, message: AstrBotMessage, *, anchor: str | None = None
    ) -> None:
        super().__init__(message.message_str, message, platform.meta(), message.session_id)
        self._fleet_platform = platform
        self._fleet_anchor = anchor
        self._fleet_umo = self.unified_msg_origin
        self._fleet_target = platform._message_target(message)
        self._fleet_lock = asyncio.Lock()
        self._fleet_terminal: FleetDeliveryError | None = None
        self._fleet_receipts: list[FleetReceipt] = []
        self._fleet_confirmed: dict[str, FleetReceipt] = {}

    @property
    def fleet_receipts(self) -> tuple[FleetReceipt, ...]:
        return tuple(self._fleet_receipts)

    def _fail(self, code: str) -> FleetDeliveryError:
        if self._fleet_terminal is None:
            self._fleet_terminal = FleetDeliveryError(code)
        self.stop_event()
        self.clear_result()
        return self._fleet_terminal

    async def send(self, message: MessageChain) -> None:
        async with self._fleet_lock:
            if self._fleet_terminal is not None:
                raise self._fleet_terminal
            try:
                self._fleet_platform._require_active()
                if not self._fleet_anchor or self.unified_msg_origin != self._fleet_umo:
                    raise FleetDeliveryError("reply_anchor_required")
                text = _plain_text(message)
                digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                if digest in self._fleet_confirmed:
                    return  # Concurrent/repeated identical replies use the same durable key.
                core = self._fleet_platform._core
                if core is None:
                    raise FleetDeliveryError("platform_not_running")
                try:
                    result = await core.send(self._fleet_target, text, reply_to=self._fleet_anchor)
                except asyncio.CancelledError:
                    self._fleet_receipts.append(FleetReceipt(digest, False, error="delivery_interrupted"))
                    self._fail("delivery_interrupted")
                    raise
                except Exception:
                    self._fleet_receipts.append(FleetReceipt(digest, False, error="delivery_not_confirmed"))
                    raise FleetDeliveryError("delivery_not_confirmed") from None
                if not result.success or not result.message_id:
                    self._fleet_receipts.append(FleetReceipt(digest, False, error="delivery_not_confirmed"))
                    raise FleetDeliveryError("delivery_not_confirmed")
                receipt = FleetReceipt(digest, True, str(result.message_id))
                self._fleet_receipts.append(receipt)
                self._fleet_confirmed[digest] = receipt
                # The host's base implementation marks metrics/_has_send_oper.
                # It must NEVER be invoked before a confirmed transport receipt.
                await super().send(message)
            except FleetDeliveryError as exc:
                raise self._fail(exc.code) from None
            except Exception:
                # Host bookkeeping must not leak raw exceptions or permit a
                # later segment to bypass an unexpected failure.
                raise self._fail("host_send_bookkeeping_failed") from None

    async def send_streaming(self, generator: Any, use_fallback: bool = False) -> None:
        raise self._fail("streaming_not_supported")

    def get_client(self) -> object:
        raise FleetDeliveryError("raw_client_not_supported")


class PrivateFleetMessageEvent(NativePrivateExecutionMixin, FleetMessageEvent):
    """Opt-in private acceptance event using the standard native event lifecycle."""

    def __init__(self, *args, physical_account: str | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._fleet_physical = physical_account

    async def send(self, message: MessageChain) -> None:
        core = getattr(self._fleet_platform, "_core", None)
        if isinstance(core, PrivateReplyCore):
            core._new_diag_event(self, "reply_start", requested=True)
        self.require_private_execution()
        chain = getattr(message, "chain", None)
        if not isinstance(chain, list) or len(chain) != 1 or type(chain[0]) is not Plain:
            raise self._fail("single_plain_required")
        text = _plain_text(message)
        if (
            self._fleet_confirmed
            and hashlib.sha256(text.encode("utf-8")).hexdigest() not in self._fleet_confirmed
        ):
            raise self._fail("single_reply_required")
        core = self._fleet_platform._core
        try:
            await super().send(message)
        except BaseException:
            core._new_diag_event(self, "reply_failed", failed=True)
            raise
        else:
            core._new_diag_event(self, "reply_returned", confirmed=bool(self._fleet_confirmed))


class OneBotFleetPlatform(Platform):
    """Manager-compatible platform; the plugin owns the revocable capability."""

    def __init__(
        self,
        platform_config: dict,
        platform_settings: dict,
        event_queue: asyncio.Queue,
        *,
        capability: Callable[[], bool] | None = None,
    ) -> None:
        self._capability = capability
        self._require_active()
        if platform_config.get("enable") is not True:
            raise FleetDeliveryError("platform_not_enabled")
        platform_id = platform_config.get("id")
        if not isinstance(platform_id, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", platform_id) is None:
            raise FleetDeliveryError("invalid_platform_id")
        super().__init__(platform_config, event_queue)
        self._platform_id = platform_id
        self._platform_settings = platform_settings
        try:
            self.settings = Settings.from_mapping(platform_config.get("fleet", {}))
        except Exception:
            raise FleetDeliveryError("invalid_fleet_config") from None
        self._private_scope: PrivateReplyScope | None = None
        policy = platform_config.get("private_reply", {"enabled": False})
        if (
            not isinstance(policy, dict)
            or type(policy.get("enabled")) is not bool
            or type(policy.get("allow_new_conversation", False)) is not bool
        ):
            raise FleetDeliveryError("invalid_private_reply_policy")
        if policy["enabled"]:
            try:
                if set(policy) not in (
                    {"enabled", "operator_id", "physical_account"},
                    {"enabled", "operator_id", "physical_account", "allow_new_conversation"},
                ):
                    raise ValueError
                self._private_scope = PrivateReplyScope(
                    policy["operator_id"],
                    policy["physical_account"],
                    policy.get("allow_new_conversation", False),
                )
                if (
                    self.settings.publisher.enabled
                    or not Path(self.settings.state_path).is_absolute()
                    or set(self.settings.allowed_users) != {self._private_scope.operator_id}
                    or self.settings.allowed_groups
                    or self._private_scope.physical_account not in {a.id for a in self.settings.accounts}
                ):
                    raise ValueError
            except Exception:
                raise FleetDeliveryError("invalid_private_reply_policy") from None
        elif set(policy) != {"enabled"}:
            raise FleetDeliveryError("invalid_private_reply_policy")
        self._core: FleetCore | None = None
        self._stop = asyncio.Event()
        self._running = False

    def _require_active(self) -> None:
        if self._capability is None or not self._capability():
            raise FleetDeliveryError("plugin_not_active")
        config = getattr(self, "config", None)
        if config is not None and config.get("enable") is not True:
            raise FleetDeliveryError("platform_not_enabled")

    def _private_enabled(self) -> bool:
        try:
            self._require_active()
            return self._running and not self._stop.is_set()
        except Exception:
            return False

    @staticmethod
    def _log_new_diagnostics(phase: str, flags: dict[str, bool]) -> None:
        # Temporary, fixed vocabulary only; never format a native/raw object.
        fields = PrivateReplyCore._NEW_DIAG_FIELDS.get(phase) if type(phase) is str else None
        if fields is None or set(flags) != set(fields) or any(type(v) is not bool for v in flags.values()):
            return
        from astrbot.api import logger

        logger.info(
            "FLEET_NEW_DIAG phase="
            + phase
            + " "
            + " ".join(field + ("=true" if flags[field] else "=false") for field in fields)
        )

    def _private_event_source(self, event: object) -> EventSource:
        if type(event) is not PrivateFleetMessageEvent or event._fleet_platform is not self:
            raise FleetDeliveryError("native_private_event_required")
        message = event.message_obj
        if (
            message.type != MessageType.FRIEND_MESSAGE
            or event.session.message_type != message.type
            or event.session.platform_name != self._platform_id
            or message.message_id != event._fleet_anchor
            or message.session_id != event.session_id
        ):
            raise FleetDeliveryError("private_source_changed")
        return EventSource(
            event._fleet_anchor,
            message.self_id,
            message.sender.user_id,
            message.session_id,
            "private",
            event._fleet_physical,
            event._fleet_target,
            event.unified_msg_origin,
        )

    def meta(self) -> PlatformMetadata:
        return PlatformMetadata(
            name="onebot_fleet",
            description="OneBot Fleet conservative plain-text replies",
            id=self._platform_id,
            support_streaming_message=False,
            support_proactive_message=False,
        )

    async def run(self) -> None:
        self._require_active()
        if self._running or self._stop.is_set():
            raise FleetDeliveryError("platform_already_started_or_stopped")
        self._running = True
        try:
            # Resolve only named environment variables. No tokens enter config,
            # messages, raw_message, exceptions or the plugin's metadata.
            names = {account.token_env for account in self.settings.accounts}
            names.update(client.token_env for client in self.settings.publisher.clients)
            secrets = {name: os.environ.get(name, "") for name in names}
            arguments = dict(
                state_path=Path(self.settings.state_path),
                secrets=secrets,
                message_handler=self._on_incoming,
                receive_events=True,
            )
            if self._private_scope is None:
                self._core = FleetCore(self.settings, **arguments)
            else:
                # Acceptance mode must never bootstrap a fresh pool or enter the
                # existing namespace without all named local credentials present.
                path = Path(self.settings.state_path)
                suffixes = (
                    "",
                    ".accounts.sqlite3",
                    ".budget.sqlite3",
                    ".health.sqlite3",
                    ".reads.sqlite3",
                    ".stoploss.sqlite3",
                )
                if any(not secrets[name] for name in names) or any(
                    not path.with_name(path.name + suffix).is_file() for suffix in suffixes
                ):
                    raise FleetDeliveryError("existing_pool_and_named_tokens_required")
                self._core = PrivateReplyCore(
                    self.settings,
                    **arguments,
                    enabled=self._private_enabled,
                    event_source=self._private_event_source,
                    event_active=lambda event: event._execution_active,
                    scope=self._private_scope,
                    new_diagnostics=self._log_new_diagnostics,
                )
            self._require_active()
            await self._core.connect()
            await self._stop.wait()
        except asyncio.CancelledError:
            raise
        except Exception:
            raise FleetDeliveryError("platform_runtime_failed") from None
        finally:
            try:
                await self._disconnect()
            finally:
                self._running = False

    async def _disconnect(self) -> None:
        core, self._core = self._core, None
        if core is not None:
            try:
                await core.disconnect()
            except Exception:
                raise FleetDeliveryError("platform_shutdown_failed") from None

    async def terminate(self) -> None:
        self._stop.set()
        await self._disconnect()

    def _message_target(self, message: AstrBotMessage) -> str:
        if message.type == MessageType.GROUP_MESSAGE:
            kind = "group"
        elif message.type == MessageType.FRIEND_MESSAGE:
            kind = "private"
        else:
            raise FleetDeliveryError("unsupported_message_type")
        return target(self.settings.logical_id, kind, message.session_id)

    def create_event(self, message: AstrBotMessage) -> FleetMessageEvent:
        # Public host convenience API MUST NOT manufacture a reply permission.
        event_type = PrivateFleetMessageEvent if self._private_scope is not None else FleetMessageEvent
        return event_type(self, message)

    async def _on_incoming(self, item: Any) -> None:
        self._require_active()
        if item.logical_id != self.settings.logical_id or item.chat_type not in {"private", "group"}:
            raise FleetDeliveryError("invalid_incoming")
        message = AstrBotMessage()
        message.type = MessageType.GROUP_MESSAGE if item.chat_type == "group" else MessageType.FRIEND_MESSAGE
        message.self_id = self.settings.logical_id
        message.session_id = item.chat_id
        message.message_id = item.dedup_key
        message.sender = MessageMember(user_id=item.user_id, nickname=None)
        message.message = [Plain(item.text)]
        message.message_str = item.text
        message.timestamp = item.timestamp
        message.raw_message = {"platform": "onebot_fleet", "message_id": item.dedup_key}
        if item.chat_type == "group":
            message.group_id = item.chat_id
        if self._private_scope is None:
            event = FleetMessageEvent(self, message, anchor=item.dedup_key)
        else:
            event = PrivateFleetMessageEvent(
                self,
                message,
                anchor=item.dedup_key,
                physical_account=item.physical_account,
            )
            if not isinstance(self._core, PrivateReplyCore):
                raise FleetDeliveryError("private_core_required")
            self._core.bind_event(item, event)
        event.is_at_or_wake_command = True  # Core has already admitted mention/private ingress.
        # Successful queue admission is the handoff, not completion of host work.
        # A bounded full queue raises; do not stall the core's single drain forever.
        try:
            self.commit_event(event)
            if self._private_scope is not None:
                self._core._new_diag_event(event, "queued", queued=True)
        except Exception:
            if self._private_scope is not None and self._core is not None:
                self._core.forget_event(event)
            raise FleetDeliveryError("event_queue_unavailable") from None

    async def send_by_session(self, session: Any, message_chain: MessageChain) -> None:
        self._require_active()
        event = current_message_event.get()
        if (
            not isinstance(event, FleetMessageEvent)
            or event._fleet_platform is not self
            or not event._execution_active
            or str(session) != event._fleet_umo
            or event.unified_msg_origin != event._fleet_umo
        ):
            # Context.send_message ignores False; failure MUST raise.
            raise FleetDeliveryError("active_same_session_reply_required")
        await event.send(message_chain)

    def get_client(self) -> object:
        raise FleetDeliveryError("raw_client_not_supported")
