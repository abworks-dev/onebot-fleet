"""Private, local account index. Only the account owner can add a numbered slot."""

import json
import msvcrt
import os
import re
import secrets
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

HOME = Path(os.environ["ONEBOT_FLEET_DATA"])
MAX_ACCOUNTS = 99


class Invalid(ValueError):
    pass


def check_id(value, existing):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{4,11}", value):
        raise Invalid("invalid")
    if value in existing:
        raise Invalid("duplicate")


@contextmanager
def exclusive(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def atomic(path, data):
    temp = path.with_name(uuid.uuid4().hex + ".tmp")
    with temp.open("x", encoding="utf8") as stream:
        json.dump(data, stream)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        for delay in (0, 0.01, 0.02, 0.04, 0.08, 0.16, 0.24, 0.32):
            if delay:
                time.sleep(delay)
            try:
                os.replace(temp, path)
                return
            except PermissionError:
                if delay == 0.32:
                    raise
    finally:
        if temp.exists():
            temp.unlink(missing_ok=True)


def port(value):
    if type(value) is not int or not 1024 <= value <= 65535:
        raise Invalid("range")
    return value


def ports(pair, busy):
    if not isinstance(pair, list) or len(pair) != 2:
        raise Invalid("range")
    left, right = map(port, pair)
    if left == right or left in busy or right in busy:
        raise Invalid("ports")
    return left, right


def load(home):
    profile = json.loads((home / "pool.json").read_text(encoding="utf8"))
    if profile.get("version") != 1 or not isinstance(profile.get("pool"), list):
        raise Invalid("config")
    roles, seen, occupied = {}, {profile["owner"]}, set(profile["reserved"])
    ports(profile["base"], occupied)
    for item in profile["pool"]:
        key, qq = item["key"], item["number"]
        check_id(qq, seen)
        if not re.fullmatch(r"[a-z][a-z0-9]{0,31}", key) or key in roles or len(roles) >= MAX_ACCOUNTS:
            raise Invalid("config")
        ws, ui = ports([item["ws"], item["ui"]], occupied)
        roles[key] = (qq, ws, ui, item)
        seen.add(qq)
        occupied.update((ws, ui))
    return profile, roles


def used(profile, taken, exclude=None):
    return (
        set(taken)
        | set(profile["reserved"])
        | {v for row in profile["pool"] if row["key"] != exclude for v in (row["ws"], row["ui"])}
    )


def next_ports(profile, taken):
    busy = used(profile, taken)
    a, b = profile["base"]
    for offset in range(65536 - max(a, b)):
        if a + offset not in busy and b + offset not in busy:
            return [a + offset, b + offset]
    return []


def prepare(folder, value, ws, ui):
    """Provision just a new isolated workdir. Never read a pre-existing account's configuration."""
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "operations").mkdir()
    work = folder / "app/napcat"
    directory = work / "config"
    directory.mkdir(parents=True)
    (work / "cache").mkdir()
    listener = dict(
        name="personal",
        enable=True,
        host="127.0.0.1",
        port=ws,
        messagePostFormat="array",
        reportSelfMessage=False,
        debug=False,
        token=secrets.token_hex(32),
    )
    atomic(
        directory / ("onebot11_" + value + ".json"),
        dict(
            network=dict(
                websocketServers=[listener],
                websocketClients=[],
                httpServers=[],
                httpSseServers=[],
                httpClients=[],
                plugins=[],
            )
        ),
    )
    atomic(directory / "webui.json", dict(host="127.0.0.1", port=ui, token=secrets.token_hex(32)))


def commit(home, profile):
    profile["revision"] = profile.get("revision", 0) + 1
    atomic(home / "pool.json", profile)


def append(home, profile, number, taken, custom=None):
    check_id(number, {p["number"] for p in profile["pool"]} | {profile["owner"]})
    if len(profile["pool"]) >= MAX_ACCOUNTS:
        raise Invalid("limit")
    ws, ui = ports(next_ports(profile, taken) if custom is None else custom, used(profile, taken))
    key = "a" + uuid.uuid4().hex[:12]
    root = home / "instances" / key
    if root.exists() or root.resolve() != root:
        raise Invalid("config")
    prepare(root, number, ws, ui)
    profile["pool"].append(dict(number=number, key=key, ws=ws, ui=ui))
    commit(home, profile)
    return key


def storage(home, item):
    # Each managed slot can keep its own state volume. Only an administrator's
    # on-disk registration may supply a volume, never a panel action.
    volume = Path(item.get("volume", home))
    if not volume.is_absolute() or volume.resolve() != volume or not (volume / "pool.json").is_file():
        raise Invalid("config")
    directory = volume / "instances" / item["key"]
    if directory.resolve() != directory:
        raise Invalid("config")
    return directory


def change(home, profile, key, pair, taken):
    """Only change the two port fields of a stopped, managed instance. No plaintext backup."""
    item = next(row for row in profile["pool"] if row["key"] == key)
    ws, ui = ports(pair, used(profile, taken, key))
    directory = storage(home, item) / "app/napcat/config"
    network = directory / ("onebot11_" + item["number"] + ".json")
    console = directory / "webui.json"
    for path in (network, console):
        if path.resolve() != path or path.stat().st_nlink != 1 or path.stat().st_size > 262144:
            raise Invalid("config")
    raw, web = (json.loads(p.read_text(encoding="utf-8-sig")) for p in (network, console))
    (listener,) = raw["network"]["websocketServers"]
    if (listener["port"], web["port"]) != (item["ws"], item["ui"]):
        raise Invalid("config")
    old = (item["ws"], item["ui"])
    try:
        listener["port"], web["port"] = ws, ui
        atomic(network, raw)
        atomic(console, web)
        item.update(ws=ws, ui=ui)
        commit(home, profile)
    except Exception:
        listener["port"], web["port"] = old
        atomic(network, raw)
        atomic(console, web)
        raise
