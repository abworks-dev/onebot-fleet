"""Shared binding, session and access policy. No UI, account transport or host SDK."""

import json
import time

from accounts import Invalid, atomic, check_id


def tidy(value, limit=50):
    return "".join(c for c in str(value or "") if c.isprintable()).strip()[:limit]


def new_policy(bot):
    return dict(version=1, revision=0, bot=bot, mode="independent", contacts=[], groups=[])


def read(home, default):
    path = home / "access.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf8"))
    return new_policy(default)


def validate(data, owner, bots, accounts):
    if type(data) is not dict or data.get("version") != 1 or data.get("mode") not in ("independent", "fresh"):
        raise Invalid("invalid")
    targets = {b["id"]: b for b in bots if not b.get("paused")}
    if data.get("bot") not in targets:
        raise Invalid("bot")
    if len(data["contacts"]) > 500 or len(data["groups"]) > 100:
        raise Invalid("limit")
    result = new_policy(data["bot"])
    result.update(mode=data["mode"], revision=int(data["revision"]))
    seen = set(accounts) | {owner}
    for entry in data["contacts"]:
        uid = entry["id"]
        check_id(uid, seen)
        seen.add(uid)
        result["contacts"].append(dict(id=uid, name=tidy(entry.get("name"))))
    known = set()
    for group in data["groups"]:
        gid, dest, mode = group["id"], group["bot"], group["mode"]
        check_id(gid, known)
        known.add(gid)
        if dest not in targets or not targets[dest].get("group") or dest == result["bot"]:
            raise Invalid("groupBot")
        if mode not in ("per_user", "shared") or not 1 <= len(group["members"]) <= 500:
            raise Invalid("member")
        members, ids = [], set(accounts)
        for item in group["members"]:
            check_id(item["id"], ids)
            ids.add(item["id"])
            members.append(dict(id=item["id"], name=tidy(item.get("name"))))
        result["groups"].append(
            dict(id=gid, name=tidy(group.get("name")), bot=dest, mode=mode, members=members)
        )
    return result


def compile_routes(policy, owner, bots):
    by_id = {b["id"]: b for b in bots}
    personal = by_id[policy["bot"]]
    allowed = {owner} | {row["id"] for row in policy["contacts"]}
    private = dict(project="personal", role="chief", chat_type="private", users=sorted(allowed))
    routes = [(private, personal, None)]
    groups = []
    for g in policy["groups"]:
        users = [m["id"] for m in g["members"]]
        groups.append(g["id"])
        allowed.update(users)
        routes.append(
            (
                dict(project="personal", role="group", group=g["id"], chat_type="group", users=users),
                by_id[g["bot"]],
                g["mode"],
            )
        )
    return routes, sorted(allowed), groups


def admits(policy, owner, actor, group):
    if not group:
        return actor == owner or any(r["id"] == actor for r in policy["contacts"])
    return any(g["id"] == group and any(m["id"] == actor for m in g["members"]) for g in policy["groups"])


def candidate(raw, own, bots):
    """Only authorization hints, never persist message content."""
    actor, kind = str(raw.get("user_id", "")), raw.get("message_type")
    gid = str(raw.get("group_id", "")) if kind == "group" else ""
    try:
        check_id(actor, bots)
        if kind == "group":
            check_id(gid, set())
            if not isinstance(raw.get("message"), list) or not any(
                isinstance(seg, dict)
                and seg.get("type") == "at"
                and isinstance(seg.get("data"), dict)
                and str(seg["data"].get("qq")) == own
                for seg in raw["message"]
            ):
                return None
        elif kind != "private":
            return None
        sender = raw.get("sender") or {}
        if not isinstance(sender, dict) or str(sender.get("user_id", actor)) != actor:
            return None
        return dict(
            id=actor, group=gid, name=tidy(sender.get("card") or sender.get("nickname")), at=int(time.time())
        )
    except Invalid:
        return None


def pending(home, policy, owner, entry=None):
    file = home / "requests.json"
    recent = json.loads(file.read_text(encoding="utf8")) if file.is_file() else []
    now = time.time()
    rows = [
        i for i in recent if now - 86400 < i["at"] <= now and not admits(policy, owner, i["id"], i["group"])
    ]
    if entry and not any((i["id"], i["group"]) == (entry["id"], entry["group"]) for i in rows):
        rows = [entry, *rows][:20]
        atomic(file, rows)
    return rows
