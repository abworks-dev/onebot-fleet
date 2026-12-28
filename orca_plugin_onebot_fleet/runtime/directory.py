"""On-demand lookups by the existing connection owner. Bounded, short-lived local responses."""

import asyncio
import json
import re
import time
import uuid
from contextlib import suppress

from access import tidy
from accounts import Invalid, atomic, check_id

KINDS = {"friends": "get_friend_list", "groups": "get_group_list", "members": "get_group_member_list"}


async def fill_nickname(conn, account):
    # Only the verified self, one fallback lookup per connection lifetime.
    if getattr(conn, "display_name", "") or getattr(conn, "tried_name", False) or not conn.healthy:
        return
    conn.tried_name = True
    try:
        row = await conn.rpc("get_stranger_info", {"user_id": int(account), "no_cache": False}, timeout=4)
        if conn.healthy and isinstance(row, dict) and str(row.get("user_id")) == account:
            conn.display_name = tidy(row.get("nickname"))
    except Exception:
        return


def bot_catalog(executable, home, baseline, refresh=False):
    file = home / "bots.json"
    if not refresh:
        if file.exists():
            return json.loads(file.read_text(encoding="utf8"))
        return baseline
    import subprocess

    run = subprocess.run(
        [executable, "bot", "list", "--environment", "local", "--json"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        timeout=10,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if run.returncode:
        raise Invalid("bot")
    result = json.loads(run.stdout)["result"]
    if result.get("truncated"):
        raise Invalid("bot")
    rows = []
    for item in result["bots"]:
        if item.get("hostId", "local") not in (None, "local") or item.get("paused"):
            continue
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", item.get("agent", "")):
            continue
        if item.get("name") != tidy(item.get("name"), 128):
            continue
        rows.append(
            dict(
                id=item["id"],
                name=item["name"],
                agent=item["agent"],
                group=not any(b["id"] == item["id"] or b["name"] == item["name"] for b in baseline),
            )
        )
    if len({b["name"].casefold() for b in rows}) != len(rows) or not rows:
        raise Invalid("bot")
    atomic(file, rows)
    return rows


def request(home, role, kind, group, query):
    if kind not in KINDS:
        raise Invalid("invalid")
    if kind == "members":
        check_id(group, set())
    key = uuid.uuid4().hex
    packet = home / ("query-" + key + ".json")
    reply = home / ("answer-" + key + ".json")
    atomic(packet, dict(role=role, kind=kind, group=group, query=tidy(query), expiry=time.time() + 11))
    try:
        for _ in range(120):
            if reply.is_file():
                outcome = json.loads(reply.read_text(encoding="utf8"))
                if outcome.get("ok"):
                    return outcome["rows"]
                raise Invalid("lookup")
            time.sleep(0.1)
        raise Invalid("lookup")
    finally:
        for owned in (packet, reply):
            with suppress(FileNotFoundError):
                owned.unlink()


async def answer(core, home, roles, packet):
    item = json.loads(packet.read_text(encoding="utf8"))
    kind, role = item["kind"], item["role"]
    if time.time() > item["expiry"] or kind not in KINDS or role not in roles:
        return
    result = dict(ok=False)
    try:
        key = roles[role]
        peer = core._connections[key]
        if not peer.healthy or not core._account_allowed(key) or not core._operational(key):
            raise Invalid("offline")
        params = {}
        if kind == "members":
            check_id(item["group"], set())
            params["group_id"] = int(item["group"])
        data = await peer.rpc(KINDS[kind], params, timeout=7)
        if not isinstance(data, list):
            raise Invalid("lookup")
        rows = []
        for row in data:
            identifier = str(row.get("group_id" if kind == "groups" else "user_id", ""))
            if not re.fullmatch(r"[1-9][0-9]{4,11}", identifier):
                continue
            name = tidy(
                row.get("group_name")
                if kind == "groups"
                else row.get("remark") or row.get("card") or row.get("nickname")
            )
            if item["query"].casefold() in (name + " " + identifier).casefold():
                rows.append(dict(id=identifier, name=name))
            if len(rows) == 80:
                break
        result = dict(ok=True, rows=rows)
    except Exception:
        pass
    if packet.is_file() and item["expiry"] > time.time():
        atomic(home / packet.name.replace("query-", "answer-"), result)


async def serve(core, home, roles):
    served = set()
    while True:
        for identifier in roles.values():
            if core._account_allowed(identifier) and core._operational(identifier):
                await fill_nickname(core._connections[identifier], identifier)
        paths = set(home.glob("query-*.json"))
        served.intersection_update(paths)
        for file in paths - served:
            if not re.fullmatch("query-[a-f0-9]{32}[.]json", file.name) or file.resolve() != file:
                continue
            served.add(file)
            with suppress(Exception):
                await answer(core, home, roles, file)
            await asyncio.sleep(0.55)
        for path in home.glob("answer-*.json"):
            with suppress(OSError):
                if (
                    re.fullmatch("answer-[a-f0-9]{32}[.]json", path.name)
                    and time.time() - path.stat().st_mtime > 15
                ):
                    path.unlink()
        await asyncio.sleep(0.35)
