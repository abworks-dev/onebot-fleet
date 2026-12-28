"""Opt-in same-physical fence for the standard native AstrBot host.

The historical integration checklist below describes the guard contract, not a
requirement to launch another runtime. NativePrivateExecutionMixin connects the native
host's existing event_context lifecycle to this instance-local guard. The host
and Python plugin callbacks are trusted: actively invoking private lifecycle
setters/event_context on a genuine queued object or modifying private fields is
NOT a sandbox threat this module claims to prevent. Merely inheriting a
ContextVar in a background task grants no send authority.

Integration with NativePrivateExecutionMixin:

This is NOT an installed AstrBot adapter and does not patch FleetCore or the
existing host. Public source contracts used: FleetCore._dispatch_incoming,
_admitted_payload, _reply_admitted, _choose, send; Store.inbound; AccountState
snapshot/is_allowed. No invented Core account-selection API is assumed.

Native plugin contract (trusted Python, not message/caller metadata):
* The standard native platform must preserve the SAME complete existing
  logical namespace, full configured pool, ledger and sidecar set. Instantiate
  only after the old host cleanly stops and releases its exclusive lock; NEVER
  open that state concurrently or bootstrap a new empty namespace. This module
  does not implement takeover/startup verification. This implementation task and
  its synthetic tests never open original state or launch/stop any host.
  Supply credentials explicitly; never share an old host's live connections.
* Supply enabled(), event_source(event), event_active(event). The source reader
  must extract the actual native event's anchor/logical ID/sender/chat/kind,
  sealed physical ID, target and session, not extras/text/current ContextVar.
* In its _on_incoming handler, build the new native event, seal its physical ID
  from Incoming, call bind_event(item, event), then queue that EXACT object.
  create_event convenience APIs must NOT call bind_event. Failed queue admission
  must call forget_event. Only this core's awaited ingress dispatch can bind.
* The trusted eventbus worker must set the event execution-active flag and enter
  `with core.execution(event):` around ALL processing (including model work),
  clearing the flag in finally. The worker supplies the exact dequeued event,
  not an event obtained solely from an inherited ContextVar. Direct event.send
  and send_by_session must both use this core inside that scope; keep the
  existing FleetMessageEvent plain-text/receipt/terminal-error behavior.
* Allow at most ONE original Core.send result per inbound execution (one Plain
  reply). Successful and failed results both consume this fence. A native event
  may return an already confirmed identical-text receipt locally, but must not
  call Core again or turn a changed text into a second durable intent.
  Deny proactive/publication/streaming/raw-client paths. On discarded queued
  events call forget_event; on shutdown discard all capabilities.

The native plugin selects this Core and a mixin-enabled FleetMessageEvent only
in explicit opt-in mode. No custom host or replacement scheduler is required.
NativePrivateExecutionMixin enters/exits execution from the host's existing
_execution_active lifecycle setter; native event_context is trusted to provide
that lifecycle. Python adapter callbacks are trusted code, not a sandbox against
arbitrary code with access to core internals. All private core/host hooks must be
re-reviewed against future public source versions.

Both identifiers must be configured explicitly and matched exactly.
The standby remains configured for health/login but is never a reply fallback.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass

from .config import qq_id
from .core import PUBLICATION, FleetCore, FleetSendResult, target
from .protocol import Incoming, normalize_event


def private_reply_text(text: object) -> bool:
    """Conservative private acceptance input, before native command dispatch."""
    return (
        isinstance(text, str) and bool(text.strip()) and not text.lstrip().startswith(("/", "!", "／", "！"))
    )


class PrivateReplyDenied(RuntimeError):
    """Terminal, deliberately non-sensitive local authorization failure."""


@dataclass(frozen=True)
class PrivateReplyScope:
    operator_id: str
    physical_account: str
    allow_new_conversation: bool = False

    def __post_init__(self):
        if type(self.allow_new_conversation) is not bool:
            raise ValueError("allow_new_conversation requires bool")
        # Exact IDs, not labels, suffixes, priorities or caller-selected senders.
        if (
            qq_id(self.operator_id) != self.operator_id
            or qq_id(self.physical_account) != self.physical_account
        ):
            raise ValueError("companion scope requires canonical string IDs")


@dataclass(frozen=True)
class EventSource:
    """Trusted adapter's snapshot of the real native event, never caller extras."""

    anchor: str
    logical_id: str
    user_id: str
    chat_id: str
    chat_type: str
    physical_account: str
    target: str
    session: str


@dataclass(eq=False)
class _BoundEvent:
    event: object
    source: EventSource
    payload: str
    terminal: bool = False
    started: bool = False


class PrivateReplyCore(FleetCore):
    """Instance-local private-only specialization; original send owns side effects.

    No ContextVar grants permission. Capability identity lives in per-instance
    maps keyed by the exact asyncio.Task and exact registered event object.
    Child tasks inherit neither map entries nor execution authority.
    """

    def __init__(
        self,
        *args,
        enabled: Callable[[], bool],
        event_source: Callable[[object], EventSource],
        event_active: Callable[[object], bool],
        scope: PrivateReplyScope,
        new_diagnostics: Callable[[str, dict[str, bool]], None] | None = None,
        **kwargs,
    ):
        if not all(callable(callback) for callback in (enabled, event_source, event_active)):
            raise TypeError("trusted adapter callbacks required")
        if type(scope) is not PrivateReplyScope:
            raise TypeError("PrivateReplyScope required")
        self._companion_enabled = enabled
        self._companion_source = event_source
        self._companion_active = event_active
        self._companion_scope = scope
        self._companion_dispatches = {}
        self._companion_events = {}
        self._companion_executions = {}
        self._companion_sends = {}
        self._new_diagnostics = new_diagnostics
        self._new_diag_seen = False
        self._new_diag_anchor = None
        self._new_diag_phases = set()
        super().__init__(*args, **kwargs)
        self._new_diag_emit("armed", opt_in=scope.allow_new_conversation)

    # Temporary observer-only contract: no values other than these booleans can
    # leave Core. Never use these fields or the diagnostic anchor for permission.
    _NEW_DIAG_FIELDS = {
        "armed": ("opt_in",),
        "ingress": (
            "actor_match",
            "account_match",
            "private_match",
            "normalised",
            "text_only",
            "exact_original",
            "opt_in",
        ),
        "private_gate_passed": ("passed",),
        "queued": ("queued",),
        "native_enter": ("native_available", "native_private", "no_group"),
        "native_exit": ("stopped",),
        "reply_start": ("requested",),
        "reply_returned": ("confirmed",),
        "reply_failed": ("failed",),
        "model_fallback": (
            "config_available",
            "wake_slash",
            "disable_builtin_commands",
            "native_available",
            "native_private",
            "no_group",
            "command_new",
            "registry_available",
            "builtin_new_available",
            "builtin_new_equals",
        ),
    }

    def _new_diag_emit(self, phase, *, anchor=None, **flags):
        try:
            observer = getattr(self, "_new_diagnostics", None)
            fields = self._NEW_DIAG_FIELDS.get(phase) if type(phase) is str else None
            if (
                not callable(observer)
                or fields is None
                or set(flags) != set(fields)
                or any(type(value) is not bool for value in flags.values())
                or phase in self._new_diag_phases
                or (
                    phase != "armed"
                    and phase != "ingress"
                    and (anchor is None or anchor != self._new_diag_anchor)
                )
                or (phase == "ingress" and not self._new_diag_seen)
            ):
                return
            self._new_diag_phases.add(phase)  # Consume even if the observer fails.
            observer(phase, {name: flags[name] for name in fields})
        except BaseException:
            pass  # An observer, including a cancellation-raising one, owns no business control.

    def _new_diag_ingress(self, account, raw, item):
        if not callable(getattr(self, "_new_diagnostics", None)) or self._new_diag_seen:
            return False
        try:
            scope = self._companion_scope
            if (
                not isinstance(raw, dict)
                or raw.get("post_type") != "message"
                or qq_id(raw.get("user_id")) != scope.operator_id
                or qq_id(raw.get("self_id")) != scope.physical_account
                or account.id != scope.physical_account
                or raw.get("message_type") != "private"
            ):
                return False
            segments = raw.get("message")
            if not isinstance(segments, list):
                return False
            text = "".join(
                segment["data"]["text"]
                for segment in segments
                if isinstance(segment, dict)
                and segment.get("type") == "text"
                and isinstance(segment.get("data"), dict)
                and isinstance(segment["data"].get("text"), str)
            )
            if text.strip() != "/new":
                return False
            self._new_diag_seen = True
            self._new_diag_emit(
                "ingress",
                actor_match=True,
                account_match=True,
                private_match=True,
                normalised=item is not None,
                text_only=bool(segments)
                and all(isinstance(segment, dict) and segment.get("type") == "text" for segment in segments),
                exact_original=text == "/new",
                opt_in=scope.allow_new_conversation,
            )
            return True
        except Exception:
            return False

    def _new_diag_event(self, event, phase, **flags):
        # Trace identity only: reply_start may precede the ORIGINAL execution
        # check. This lookup grants nothing and does not read the owned Store.
        try:
            if not callable(getattr(self, "_new_diagnostics", None)):
                return
            bound = self._companion_events.get(id(event))
            if bound is not None and bound.event is event and bound.source.anchor == self._new_diag_anchor:
                if phase == "native_enter":
                    flags = dict(native_available=False, native_private=False, no_group=False)
                    try:
                        private = event.is_private_chat()
                        no_group = not bool(event.get_group_id())
                        if type(private) is bool:
                            flags.update(native_available=True, native_private=private, no_group=no_group)
                    except Exception:
                        pass
                elif phase == "native_exit":
                    flags = {"stopped": False}
                    try:
                        flags["stopped"] = event.is_stopped() is True
                    except Exception:
                        pass
                self._new_diag_emit(phase, anchor=bound.source.anchor, **flags)
        except BaseException:
            pass

    async def _on_event(self, account, raw):
        # Health/login connections remain the original full configured pool.
        # Reject new non-business ingress before Core can journal it. Existing
        # queued history is not rewritten or manufactured into new native work.
        item = normalize_event(raw, account, self.settings)
        diagnostic_candidate = self._new_diag_ingress(account, raw, item)
        scope = self._companion_scope
        if (
            item is None
            or item.chat_type != "private"
            or item.physical_account != scope.physical_account
            or item.user_id != scope.operator_id
            or item.chat_id != scope.operator_id
            or not (
                private_reply_text(item.text)
                or (
                    scope.allow_new_conversation
                    and item.text == "/new"
                    # normalize_event strips whitespace. Check the validated
                    # original segments too, before Core journals anything.
                    and all(segment["type"] == "text" for segment in raw["message"])
                    and "".join(segment["data"]["text"] for segment in raw["message"]) == "/new"
                )
            )
        ):
            return
        if diagnostic_candidate:
            self._new_diag_anchor = item.dedup_key
            self._new_diag_emit("private_gate_passed", anchor=item.dedup_key, passed=True)
        await super()._on_event(account, raw)

    @staticmethod
    def _payload(item):
        return json.dumps(asdict(item), sort_keys=True, ensure_ascii=False, separators=(",", ":"))

    def _anchor(self, anchor):
        """Read only this instance's owned Store; original admission stays authoritative."""
        if self._companion_enabled() is not True or not self._running or self._store is None:
            raise PrivateReplyDenied("companion inactive")
        if not isinstance(anchor, str):
            raise PrivateReplyDenied("durable anchor required")
        row = self._store.inbound(anchor)
        if row is None or row["key"] != anchor or row["state"] not in {"handing_off", "handed_off"}:
            raise PrivateReplyDenied("durable anchor unavailable")
        item = self._admitted_payload(row["payload"])
        if item is None:
            raise PrivateReplyDenied("durable admission unavailable")
        scope = self._companion_scope
        if (
            item.dedup_key != anchor
            or item.logical_id != self.settings.logical_id
            or item.chat_type != "private"
            or item.user_id != scope.operator_id
            or item.chat_id != scope.operator_id
            or item.physical_account != scope.physical_account
            or not (private_reply_text(item.text) or (scope.allow_new_conversation and item.text == "/new"))
            or type(item.timestamp) is not int
            or item.timestamp < 0
            or not isinstance(item.id, str)
            or re.fullmatch(r"-?[0-9]+", item.id) is None
            or not isinstance(item.mentioned_bots, (tuple, list))
            or any(bot not in {a.id for a in self.settings.accounts} for bot in item.mentioned_bots)
        ):
            raise PrivateReplyDenied("source outside companion scope")
        canonical = json.dumps(
            [item.logical_id, item.chat_type, item.chat_id, item.user_id, item.timestamp, item.text],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != anchor:
            raise PrivateReplyDenied("invalid durable source")
        address = target(item.logical_id, item.chat_type, item.chat_id)
        account = next((a for a in self.settings.accounts if a.id == item.physical_account), None)
        connection = self._connections.get(item.physical_account)
        if (
            account is None
            or connection is None
            or not connection.healthy
            or not self._account_allowed(account.id)
            or not self._operational(account.id, address)
            or not self._business_allowed()
        ):
            raise PrivateReplyDenied("original physical sender unavailable")
        return item

    def _source(self, event, item):
        source = self._companion_source(event)
        expected = (
            item.dedup_key,
            item.logical_id,
            item.user_id,
            item.chat_id,
            item.chat_type,
            item.physical_account,
            target(item.logical_id, item.chat_type, item.chat_id),
        )
        if (
            type(source) is not EventSource
            or (
                source.anchor,
                source.logical_id,
                source.user_id,
                source.chat_id,
                source.chat_type,
                source.physical_account,
                source.target,
            )
            != expected
            or not isinstance(source.session, str)
            or not source.session
        ):
            raise PrivateReplyDenied("native event source mismatch")
        return source

    async def _dispatch_incoming(self, item: Incoming):
        durable = self._anchor(item.dedup_key)
        # Handoff is a one-way transition. Stored handed_off records are valid
        # reply anchors, never permission to manufacture another native event.
        row = self._store.inbound(item.dedup_key)
        if row is None or row["state"] != "handing_off":
            raise PrivateReplyDenied("fresh durable handoff required")
        if self._payload(durable) != self._payload(item):
            raise PrivateReplyDenied("incoming differs from durable source")
        task = asyncio.current_task()
        if task is None or task in self._companion_dispatches:
            raise PrivateReplyDenied("invalid ingress task")
        self._companion_dispatches[task] = item
        # A failed handoff must not leave registered queued capabilities usable.
        before = set(self._companion_events)
        try:
            await super()._dispatch_incoming(item)
        except BaseException:
            for key in set(self._companion_events) - before:
                bound = self._companion_events[key]
                if bound.source.anchor == item.dedup_key:
                    self.forget_event(bound.event)
            raise
        finally:
            self._companion_dispatches.pop(task, None)

    def bind_event(self, item: Incoming, event: object) -> None:
        """Trusted ingress hook only; a stored/fabricated native event cannot bind."""
        task = asyncio.current_task()
        if task is None or self._companion_dispatches.get(task) is not item:
            raise PrivateReplyDenied("trusted ingress dispatch required")
        durable = self._anchor(item.dedup_key)
        if self._payload(durable) != self._payload(item):
            raise PrivateReplyDenied("incoming differs from durable source")
        source = self._source(event, durable)
        if self._companion_active(event) is not False:
            raise PrivateReplyDenied("new inactive native event required")
        if id(event) in self._companion_events or any(
            bound.source.anchor == source.anchor for bound in self._companion_events.values()
        ):
            raise PrivateReplyDenied("event already bound")
        self._companion_events[id(event)] = _BoundEvent(event, source, self._payload(durable))

    def forget_event(self, event: object) -> None:
        """Revoke on queue failure/discard; cannot grant or renew authorization."""
        bound = self._companion_events.get(id(event))
        if bound is not None and bound.event is event:
            bound.terminal = True
            self._companion_events.pop(id(event), None)

    def _validate(self, bound):
        if (
            bound.terminal
            or self._companion_events.get(id(bound.event)) is not bound
            or self._companion_active(bound.event) is not True
        ):
            raise PrivateReplyDenied("active registered event required")
        item = self._anchor(bound.source.anchor)
        if self._payload(item) != bound.payload or self._source(bound.event, item) != bound.source:
            raise PrivateReplyDenied("event or durable source changed")
        return item

    @contextmanager
    def execution(self, event: object) -> Iterator[None]:
        """Trusted worker hook around one exact queued event; always revokes on exit."""
        task = asyncio.current_task()
        bound = self._companion_events.get(id(event))
        if (
            task is None
            or bound is None
            or bound.event is not event
            or bound.started
            or task in self._companion_executions
        ):
            raise PrivateReplyDenied("registered execution required")
        bound.started = True
        try:
            self._validate(bound)
            self._companion_executions[task] = bound
            self._new_diag_event(event, "native_enter")
            yield
        finally:
            if self._companion_executions.get(task) is bound:
                self._new_diag_event(event, "native_exit")
            self._companion_executions.pop(task, None)
            self._companion_sends.pop(task, None)
            self.forget_event(event)

    def _current_send(self):
        task = asyncio.current_task()
        bound = self._companion_sends.get(task)
        if bound is None or self._companion_executions.get(task) is not bound:
            raise PrivateReplyDenied("same-task active reply required")
        return bound, self._validate(bound)

    def _reply_admitted(self, reply_to, chat_id):
        try:
            bound, _ = self._current_send()
            return (
                reply_to == bound.source.anchor
                and chat_id == bound.source.target
                and super()._reply_admitted(reply_to, chat_id)
            )
        except Exception:
            return False

    async def _choose(self, kind, identifier):
        # Private-only: no group membership RPC, primary selection, promotion or
        # rewriting admission. Original send repeats admission/health checks.
        try:
            _, item = self._current_send()
            if kind != "private" or identifier != item.chat_id:
                return None
            account = next(a for a in self.settings.accounts if a.id == item.physical_account)
            revision = self._admission.snapshot(account.id)["revision"]
            if not self._account_allowed(account.id, revision):
                return None
            return account, self._connections[account.id], revision
        except Exception:
            return None

    async def send(self, chat_id, content, reply_to=None, metadata=None) -> FleetSendResult:
        task = asyncio.current_task()
        bound = self._companion_executions.get(task)
        try:
            if bound is None or task in self._companion_sends or PUBLICATION.get() is not None:
                raise PrivateReplyDenied("same-task active reply required")
            self._validate(bound)
            if metadata is not None or chat_id != bound.source.target or reply_to != bound.source.anchor:
                raise PrivateReplyDenied("exact anchored reply required")
        except Exception:
            return FleetSendResult(False, error="companion reply denied", retryable=False)
        self._companion_sends[task] = bound
        try:
            # Do not copy or bypass the original durable key, receipts, budget,
            # admission, stoploss, pre-dispatch checks or uncertain-send logic.
            result = await super().send(chat_id, content, reply_to=reply_to, metadata=None)
            # Set only AFTER the original call: its internal admission rechecks
            # must remain live. No second text may mint another durable key.
            bound.terminal = True
            return result
        except BaseException:
            # Even unexpected exceptions cannot renew this execution capability.
            # This releases ONLY local routing state, never a durable budget
            # charge, intent tombstone, receipt or uncertainty fence.
            bound.terminal = True
            raise
        finally:
            self._companion_sends.pop(task, None)

    async def _stop(self):
        for bound in self._companion_events.values():
            bound.terminal = True
        self._companion_events.clear()
        self._companion_dispatches.clear()
        self._companion_executions.clear()
        self._companion_sends.clear()
        await super()._stop()


class NativePrivateExecutionMixin:
    """Bridge native event_context's active flag to a task-bound guard scope.

    Put this mixin BEFORE FleetMessageEvent in the event MRO. Ingress must seal
    source identity and bind_event before queue admission; convenience-created
    events remain unbound. Native event_context is the trusted scope-minting
    entry point, not an authorization sandbox against malicious Python plugins.
    No custom scheduler, context inheritance, stack inspection or host patch is
    used. The base event constructor's initial False assignment is side-effect
    free. Native nested event_context scopes do not assign True a second time.
    """

    @property
    def _execution_active(self):
        return getattr(self, "_native_active", False)

    @_execution_active.setter
    def _execution_active(self, active):
        if active is not True:
            scope = getattr(self, "_native_scope", None)
            self._native_scope = None
            try:
                if scope is not None:
                    scope.__exit__(None, None, None)
            except BaseException:
                # Native finally MUST reach its ContextVar reset. Revocation is
                # repeated defensively without exposing raw exception details.
                self._native_cleanup_failed = True
                core = getattr(getattr(self, "_fleet_platform", None), "_core", None)
                if core is not None:
                    core.forget_event(self)
            finally:
                self._native_active = False
                self._native_task = None
            return
        if self._execution_active:
            raise PrivateReplyDenied("native event already active")
        platform = getattr(self, "_fleet_platform", None)
        core = getattr(platform, "_core", None)
        if not isinstance(core, PrivateReplyCore):
            raise PrivateReplyDenied("private native core required")
        task = asyncio.current_task()
        if task is None:
            raise PrivateReplyDenied("native task required")
        self._native_active = True
        self._native_task = task
        scope = core.execution(self)
        try:
            scope.__enter__()
        except BaseException:
            # The host sets True before entering its own try/finally. A failed
            # setter must therefore perform its own complete local rollback.
            self._native_active = False
            self._native_task = None
            self._native_scope = None
            raise
        self._native_scope = scope

    def require_private_execution(self):
        task = asyncio.current_task()
        core = getattr(self._fleet_platform, "_core", None)
        if (
            not self._execution_active
            or task is None
            or getattr(self, "_native_task", None) is not task
            or not isinstance(core, PrivateReplyCore)
        ):
            raise PrivateReplyDenied("same-task native execution required")
        bound = core._companion_executions.get(task)
        if bound is None or bound.event is not self:
            raise PrivateReplyDenied("registered native execution required")
        # Permit a cached identical ACK after the single attempt was consumed,
        # but never skip rechecking durable identity and current safety gates.
        item = core._anchor(bound.source.anchor)
        if (
            core._companion_events.get(id(self)) is not bound
            or core._payload(item) != bound.payload
            or core._source(self, item) != bound.source
        ):
            raise PrivateReplyDenied("native source changed")

    async def send(self, message):
        self.require_private_execution()
        return await super().send(message)
