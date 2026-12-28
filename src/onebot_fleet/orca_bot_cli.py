"""Orca 1.4.323 public CLI. Only the fixed local JSON commands below are exposed."""

import asyncio
import os
import re
import subprocess
import uuid
from contextlib import suppress
from pathlib import Path

from .gateway_config import strict_json

_REMOTE_FLAGS = (
    "server",
    "serverId",
    "clientId",
    "paired",
    "hostName",
    "remote",
    "isRemote",
    "on",
    "onClient",
    "onServer",
)
_UNUSABLE_TRUE = ("paused", "disabled", "unavailable", "archived", "isArchived")
_UNUSABLE_FALSE = ("enabled", "available", "canUse")
_WAIT_NONZERO_STATUSES = frozenset({"timed_out", "shared", "unproven", "fenced", "refused"})


class OrcaError(RuntimeError):
    def __init__(self, operation=None):
        self.operation = operation
        super().__init__("unconfirmed Orca operation")


class Refused(OrcaError):
    """A positively known refusal, distinct from a lost or ambiguous receipt."""


def _require(ok):
    if not ok:
        raise OrcaError()


def _rows(result, key):
    rows = result.get(key)
    _require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows))
    return rows


def _unique(rows):
    _require(len(rows) == 1)
    return rows[0]


def _identifier(value):
    _require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,180}", value))
    return value


def _raw_session(value):
    ident = _identifier(value)
    raw = ident.removeprefix("orca_session_id:")
    return _identifier(raw)


def _address(raw_id):
    return "orca_session_id:" + _raw_session(raw_id)


def _local(row):
    if not isinstance(row, dict):
        return False
    host = row.get("hostId")
    if host is not None and host != "local":
        return False
    if row.get("isLocal") is False or row.get("local") is False:
        return False
    return not any(row.get(key) for key in _REMOTE_FLAGS)


def _usable(row):
    return (
        _local(row)
        and not any(row.get(key) for key in _UNUSABLE_TRUE)
        and not any(row.get(key) is False for key in _UNUSABLE_FALSE)
    )


def _worktree_id(value):
    _require(
        isinstance(value, str)
        and value.strip() == value
        and bool(value)
        and value.isprintable()
        and not value.startswith("-")
    )
    return value


class OrcaCLI:
    def __init__(self, config):
        self._command = (str(config.executable),)
        self.agent = config.agent
        self._bot_ids = dict(getattr(config, "bot_ids", {}) or {})
        self._read_retry_delay = 0.25
        # Never pass through gateway credentials or ambient Orca caller, target
        # and pairing overrides. Windows requires SystemRoot to create a process.
        self._env = {
            k: os.environ[k]
            for k in (
                "SystemRoot",
                "WINDIR",
                "USERPROFILE",
                "APPDATA",
                "LOCALAPPDATA",
                "HOME",
                "TEMP",
                "TMP",
                "TMPDIR",
                "XDG_RUNTIME_DIR",
            )
            if k in os.environ and k.lower() != config.token_env.lower()
        }

    async def _reap(self, proc):
        if proc is None or proc.returncode is not None:
            return
        if os.name == "nt" and proc.pid:
            taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
            if taskkill.is_file():
                with suppress(OSError, subprocess.SubprocessError):
                    subprocess.run(
                        [str(taskkill), "/PID", str(proc.pid), "/T", "/F"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=3,
                        check=False,
                    )
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
        # Drain the pipe after kill, including when its buffer was full.
        with suppress(OSError, TimeoutError, asyncio.CancelledError):
            async with asyncio.timeout(3):
                await proc.communicate()

    async def _call(self, *args, timeout=25):
        proc = None
        try:
            async with asyncio.timeout(timeout):
                proc = await asyncio.create_subprocess_exec(
                    *self._command,
                    *args,
                    "--environment",
                    "local",
                    "--json",
                    env=self._env,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    await proc.stdout.readexactly(8 * 1024 * 1024 + 1)
                except asyncio.IncompleteReadError as exc:
                    raw = exc.partial
                else:
                    raise OrcaError()
                code = await proc.wait()
            data = strict_json(raw.decode("utf-8"))
            _require(isinstance(data, dict) and isinstance(data.get("id"), str) and data["id"])
            if data.get("ok") is False and args[:2] == ("agent", "launch"):
                error = data.get("error")
                details = error.get("data") if isinstance(error, dict) else None
                if isinstance(details, dict) and details.get("operationId"):
                    raise OrcaError(_identifier(details["operationId"]))
            _require(data.get("ok") is True and "error" not in data and isinstance(data.get("result"), dict))
            result = data["result"]
            if args[:2] == ("agent", "wait"):
                _require(code == 0 or result.get("status") in _WAIT_NONZERO_STATUSES)
            else:
                _require(code == 0)
            return code, result
        except (ValueError, OSError, RecursionError, OverflowError):
            raise OrcaError() from None
        finally:
            await self._reap(proc)

    async def workspace(self, bot):
        _require(
            isinstance(bot, str)
            and 1 <= len(bot) <= 128
            and bot == bot.strip()
            and bot.isprintable()
            and not bot.startswith("-")
        )
        _, catalog = await self._call("bot", "list")
        _require(not catalog.get("truncated"))
        local_bots = [r for r in _rows(catalog, "bots") if _local(r)]
        selected = _unique([r for r in local_bots if r.get("name") == bot])
        expected_id = self._bot_ids.get(bot)
        selected_id = _identifier(selected.get("id"))
        _require(
            _usable(selected)
            and (expected_id is None or selected_id == expected_id)
            and isinstance(selected.get("agent"), str)
            and selected["agent"] == self.agent
            and sum(1 for r in local_bots if r.get("id") == selected_id) == 1
            and sum(1 for r in local_bots if r.get("name") == selected["name"]) == 1
        )
        _, ps = await self._call("worktree", "ps", "--limit", "500")
        _require(not ps.get("truncated"))
        scope = ps.get("hostScope")
        if scope is not None:
            _require(
                isinstance(scope, dict)
                and isinstance(scope.get("hostIds"), list)
                and "local" in scope["hostIds"]
            )
        rows = _rows(ps, "worktrees")
        match = _unique(
            [r for r in rows if r.get("botHome") is True and r.get("bot") == selected["name"] and _local(r)]
        )
        _require(_usable(match))
        bot_id = match.get("botId")
        _require(bot_id is None or bot_id == selected["id"])
        return _worktree_id(match.get("worktreeId"))

    async def chats(self, bot):
        _, result = await self._call("bot", "chats", "--bot", bot)
        _require(not result.get("truncated") and result.get("bot") == bot)
        rows = _rows(result, "chats")
        seen = set()
        chats = {}
        for row in rows:
            raw_id = _identifier(row.get("id"))
            _require(raw_id not in seen)
            seen.add(raw_id)
            chat = _address(raw_id)
            chats[chat] = row
        return chats

    async def launch(self, workspace):
        _, result = await self._call(
            "agent",
            "launch",
            "--agent",
            self.agent,
            "--worktree",
            workspace,
            "--surface",
            "chat",
            timeout=45,
        )
        outcome = result.get("outcome")
        _require(
            isinstance(outcome, dict)
            and outcome.get("kind") == "structured"
            and result.get("worktreeId") == workspace
            and isinstance(outcome.get("sessionId"), str)
            and bool(outcome["sessionId"])
        )
        return _address(outcome["sessionId"])

    async def verify(self, bot, workspace, chat, chats=None):
        raw_id = _raw_session(chat)
        if chats is None:
            chats = await self.chats(bot)
        row = chats.get(chat)
        _require(
            row is not None
            and _usable(row)
            and row.get("home") is False
            and row.get("homeOf") is None
            and row.get("closed") is False
            and row.get("self") is not True
            and not raw_id.startswith("bot-group-member-")
        )
        _, result = await self._call("agent", "show", _address(raw_id))
        places = _rows(result, "places")
        _require(
            _local(result)
            and result.get("kind") == "chat"
            and result.get("orcaSessionId") == raw_id
            and len(places) <= 1
        )
        if places:
            place = places[0]
            _require(
                _usable(place)
                and place.get("kind") == "chat"
                and place.get("orcaSessionId") == raw_id
                and place.get("worktreeId") == workspace
                and (place.get("agent") is None or place.get("agent") == self.agent)
            )

    async def send(self, chat, text):
        raw_id = _raw_session(chat)
        marker = "[OneBotFleet " + uuid.uuid4().hex + "]"
        prompt = (
            "以这一行作为最终纯文本回复的第一行（原样保留，不得调用工具、执行命令或批准操作）："
            + marker
            + "\n\n"
            + text
        )
        _, result = await self._call(
            "agent",
            "send",
            "--id",
            _address(raw_id),
            "--text",
            prompt,
            timeout=45,
        )
        receipt = result.get("receipt")
        _require(
            result.get("status") == "accepted"
            and isinstance(receipt, dict)
            and receipt.get("kind") == "chat"
            and receipt.get("orcaSessionId") == raw_id
        )
        return _identifier(receipt.get("requestId")), prompt, marker

    async def wait(self, chat, request):
        raw_id = _raw_session(chat)
        code, result = await self._call("agent", "wait", request, "--timeout", "10")
        _require(result.get("requestId") == request)
        session = result.get("orcaSessionId")
        _require(session is None or session == raw_id)
        status = result.get("status")
        if status == "timed_out" and code == 2:
            _require(result.get("turn") in (None, "own"))
            return False
        if status == "refused" and code == 1:
            raise Refused()
        _require(status == "done" and code == 0 and session == raw_id and result.get("turn") == "own")
        if result.get("outcome") == "failed":
            raise Refused()
        _require(result.get("outcome") == "success")
        return True

    async def read(self, chat, prompt, marker):
        raw_id = _raw_session(chat)
        for attempt in range(3):
            _, result = await self._call("agent", "read", _address(raw_id), "--limit", "100")
            _require(
                result.get("orcaSessionId") == raw_id
                and result.get("kind") == "chat"
                and result.get("shortened") is not True
            )
            entries = _rows(result, "entries")
            if result.get("state") != "working":
                openers = [
                    idx
                    for idx, entry in enumerate(entries)
                    if entry.get("kind") == "message"
                    and entry.get("role") == "user"
                    and entry.get("text") == prompt
                ]
                if len(openers) > 1:
                    raise OrcaError()
                if len(openers) == 1:
                    opener_idx = openers[0]
                    _require(entries[opener_idx].get("shortened") is not True)
                    final_entry = None
                    for entry in entries[opener_idx + 1 :]:
                        if entry.get("kind") != "message":
                            continue
                        if entry.get("role") == "user":
                            break
                        if entry.get("role") == "assistant":
                            final_entry = entry
                    if final_entry is not None:
                        _require(
                            final_entry.get("shortened") is not True
                            and not final_entry.get("attachments")
                            and isinstance(final_entry.get("text"), str)
                        )
                        raw_answer = final_entry["text"].strip()
                        first_line = raw_answer.splitlines()[0] if raw_answer else ""
                        if first_line == marker:
                            reply = raw_answer[len(marker) :].strip()
                            _require(
                                bool(reply)
                                and len(reply) <= 4000
                                and marker not in reply
                                and "[CQ:" not in reply
                                and "\x00" not in reply
                            )
                            return reply
            if attempt < 2 and self._read_retry_delay > 0:
                await asyncio.sleep(self._read_retry_delay)
        raise OrcaError()
