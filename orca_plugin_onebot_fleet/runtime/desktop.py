"""Fixed Windows controls for the local Orca panel. Status never dials a socket."""

import base64
import ctypes as ct
import ipaddress
import json
import re
import socket
import struct
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import access  # noqa: E402 - isolated runtime path is configured above
import accounts  # noqa: E402 - isolated runtime path is configured above
import directory  # noqa: E402 - isolated runtime path is configured above
import stability  # noqa: E402 - isolated runtime path is configured above
from accounts import Invalid  # noqa: E402 - isolated runtime path is configured above

HOME = accounts.HOME
PROFILE, ROLES = accounts.load(HOME)

OWNER = PROFILE["owner"]
LEDGER = Path(PROFILE["ledger"])
PORT = PROFILE["gateway"]
PYW = Path(sys.executable).with_name("pythonw.exe")
LEDGERS = (
    "",
    ".accounts.sqlite3",
    ".health.sqlite3",
    ".reads.sqlite3",
    ".budget.sqlite3",
    ".stoploss.sqlite3",
    ".publications.sqlite3",
)


def root_of(role):
    return accounts.storage(HOME, ROLES[role][3])


def binary(role):
    return Path(ROLES[role][3].get("program", PROFILE["program"])) / "node.exe"


def reference(role):
    return "FLEET_" + role.upper()


STAGES = {
    "connecting",
    "ready",
    "offline",
    "stopping",
    "stopped",
    "failed",
    "conflict",
    "cancelled",
    "timeout",
    "held",
    "pending",
}
SYSTEM = ct.WinDLL("kernel32", use_last_error=True)
SYSTEM.OpenProcess.restype = ct.c_void_p
SYSTEM.CloseHandle.argtypes = [ct.c_void_p]


def process_path(pid):
    handle = SYSTEM.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        size = ct.c_ulong(32768)
        result = ct.create_unicode_buffer(size.value)
        if SYSTEM.QueryFullProcessImageNameW(ct.c_void_p(handle), 0, result, ct.byref(size)):
            return Path(result.value)
    finally:
        SYSTEM.CloseHandle(handle)


def parent_pid(pid):
    handle = SYSTEM.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        # PROCESS_BASIC_INFORMATION ends with the creating process ID.
        info = (ct.c_size_t * 6)()
        query = ct.WinDLL("ntdll").NtQueryInformationProcess
        if query(ct.c_void_p(handle), 0, ct.byref(info), ct.sizeof(info), None) == 0:
            return info[5]
    finally:
        SYSTEM.CloseHandle(handle)


def active_session(ops, pid, node):
    try:
        latest = max(ops.glob("session-*.json"), key=lambda f: f.stat().st_mtime_ns)
        report = json.loads(latest.read_text(encoding="utf-8-sig"))
        root = report["runtime_pid"]
        if (
            report.get("status") == "running"
            and process_path(root) == node
            and root in (pid, parent_pid(pid))
            and parent_pid(root) == report["supervisor_pid"]
        ):
            return report
    except (ValueError, KeyError, OSError, TypeError, AttributeError):
        pass
    return {}


def fresh_image(root, report):
    if not report or report.get("identity_mismatch") or report.get("login_confirmed_from_log"):
        return None
    try:
        start = datetime.fromisoformat(report["runtime_started_at"]).timestamp()
        image = root / "app/napcat/cache/qrcode.png"
        info = image.stat()
        if (
            image.resolve() == image
            and info.st_nlink == 1
            and 0 < info.st_size <= 131072
            and info.st_mtime >= start
            and 0 <= time.time() - info.st_mtime < 180
        ):
            return image
    except (KeyError, OSError, ValueError, TypeError):
        pass
    return None


def sockets():
    """Local port, address, state, PID and peer port. Include wildcard IPv6 binds."""
    read = ct.WinDLL("iphlpapi").GetExtendedTcpTable
    for family, stride in ((socket.AF_INET, 24), (socket.AF_INET6, 56)):
        size = ct.c_ulong(16384)
        for _ in range(4):
            buf = ct.create_string_buffer(size.value)
            code = read(buf, ct.byref(size), False, family, 5, 0)
            if code == 0:
                break
            if code != 122:
                raise OSError("tcp")
        else:
            raise OSError("tcp")
        for i in range(struct.unpack_from("<I", buf)[0]):
            off = 4 + i * stride
            if stride == 24:
                state, addr, port, _, remote, pid = struct.unpack_from("<I4sIIII", buf, off)
            else:
                addr, _, port, _, _, remote, state, pid = struct.unpack_from("<16sII16sIIII", buf, off)
            port, remote = socket.ntohs(port & 65535), socket.ntohs(remote & 65535)
            if state in (2, 5):
                yield port, str(ipaddress.ip_address(addr)), state, pid, remote


def busy(file):
    # Windows refuses a read overlapping the supervisor's mandatory byte lock.
    try:
        with file.open("rb", buffering=0) as stream:
            stream.read(1)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


def owner_available(rows):
    return not any(busy(Path(p)) for p in PROFILE.get("ownerLocks", [])) and not any(
        port in set(PROFILE["reserved"]) - {PORT} and state == 2 for port, _, state, _, _ in rows
    )


def login_hint(report, marker, ready):
    """A WebUI listener alone does not imply that QQ has produced a login code."""
    if not report or ready:
        return ""
    if marker == "login":
        return "initializing"
    phases = report.get("phases", [])
    if "duplicate" in phases:
        return "duplicate"
    if marker == "qr":
        return "qr"
    try:
        elapsed = time.time() - datetime.fromisoformat(report["runtime_started_at"]).timestamp()
    except (KeyError, ValueError, TypeError):
        return ""
    if report.get("qr_or_interactive_login_requested"):
        return "expired"
    if elapsed >= 18:
        return "network" if "network" in phases and "connected" not in phases else "no_code"
    return "waiting"


def inspect_role(role, rows, owner=None):
    account, port, ui, filename = ROLES[role]
    root = root_of(role)
    ops = root / "operations"
    node = binary(role)
    script = HERE / "managed_napcat.py"
    listeners = [r for r in rows if r[0] in (port, ui) and r[2] == 2]
    pids = {r[3] for r in listeners}
    occupied = [r for r in rows if r[0] == port and r[2] == 5]
    local = all(r[1] in ("127.0.0.1", "::1") for r in listeners)
    verified = local and len(pids) == 1 and process_path(next(iter(pids))) == node
    bound = {r[0] for r in listeners if r[1] == "127.0.0.1"} if verified else set()
    other = any(
        not owner
        or not any(
            x[0] == r[4] and x[4] == port and x[2] == 5 and x[3] == owner and x[1] == "127.0.0.1"
            for x in rows
        )
        for r in occupied
    )
    locked = busy(ops / "supervisor.lock")
    report = active_session(ops, next(iter(pids)), node) if verified and locked else {}
    marker = (
        "wrong"
        if report.get("identity_mismatch")
        else "login"
        if report.get("login_confirmed_from_log")
        else "qr"
        if fresh_image(root, report)
        else "none"
    )
    clash = bool((listeners and not report) or other or len(occupied) > 1 or marker == "wrong")
    phase = login_hint(report, marker, port in bound)
    renew = (
        phase in {"qr", "expired", "network", "duplicate", "no_code"}
        and not clash
        and not report.get("login_marker_seen_without_identity")
        and not report.get("login_confirmed_from_log")
        and not occupied
    )
    return dict(
        launch=not (listeners or occupied or locked) and script.is_file() and node.is_file(),
        supervised=bool(report),
        renew=renew,
        stale=phase == "expired",
        loginPhase=phase,
        port=port,
        admin=ui,
        running=bool(locked or listeners),
        ui=phase == "qr" and not clash,
        ws=port in bound and locked and not clash,
        conflict=clash,
        marker=marker,
    )


def telemetry():
    try:
        value = json.loads((HOME / "runtime.json").read_text(encoding="utf8"))
        pid, stage, at = value["pid"], value["stage"], value["at"]
        if type(pid) is not int or type(at) not in (int, float) or stage not in STAGES:
            return {}
        live = (
            stage in {"connecting", "ready", "offline", "stopping", "held"}
            and 0 <= time.time() - at < 12
            and busy(HOME / "personal.lock")
            and process_path(pid) in {PYW, Path(sys._base_executable).resolve().with_name("pythonw.exe")}
        )
        if not live and stage in {"connecting", "ready", "offline", "stopping", "held"}:
            return {}
        data = {key: value.get(key) is True for key in ("subscribed", "working", "policyError")}
        data["revision"] = value.get("revision", 0)
        data["online"] = [key for key in ROLES if live and key in value.get("online", [])]
        for key in ("received", "sent", "uncertain", "lastAck"):
            n = value.get(key)
            data[key] = n if type(n) is int and 0 <= n < 2**32 else 0
        data["slots"] = {
            k: {name: row.get(name, 0) for name in ("received", "sent", "uncertain", "lastAck")}
            for k, row in value.get("slots", {}).items()
            if k in ROLES
        }
        return dict(data, stage=stage, live=live, pid=pid if live else None)
    except (OSError, AttributeError, ValueError, KeyError, TypeError, OverflowError):
        return {}


def snapshot():
    rows = list(sockets())
    service = telemetry()
    owner = service.pop("pid", None)
    roles = {role: inspect_role(role, rows, owner) for role in ROLES}
    old = owner_available(rows)
    gateway = any(r[0] == PORT and r[2] == 2 and r[3] != owner for r in rows)
    lock = busy(Path(str(LEDGER) + ".lock"))
    ledgers = all(Path(str(LEDGER) + s).is_file() for s in LEDGERS if s != ".publications.sqlite3")
    if not any(Path(str(LEDGER) + s).exists() for s in LEDGERS):
        ledgers = True
    allowed = old and not gateway and not lock and ledgers and not busy(HOME / "personal.lock")
    safe = allowed and not any(item["conflict"] for item in roles.values())
    can_service = bool(
        owner
        and service["live"]
        and old
        and not gateway
        and lock
        and ledgers
        and any(r[0] == PORT and r[2] == 2 and r[3] == owner for r in rows)
    )
    for item in roles.values():
        isolated = can_service and not item["conflict"] and not item["ws"]
        item["launch"] &= safe or isolated
        item["stale"] &= safe or isolated
        item["renew"] &= safe or isolated
    taken = {r[0] for r in rows if r[2] == 2}
    return dict(
        **roles,
        order=list(ROLES),
        nextPair=accounts.next_ports(PROFILE, taken),
        base=PROFILE["base"],
        revision=PROFILE.get("revision", 0),
        installed=True,
        gatewayPort=PORT,
        conflict=not old or gateway or (lock and not owner),
        canAdd=safe and len(ROLES) < accounts.MAX_ACCOUNTS,
        poolBusy=lock,
        ledgers=ledgers,
        service=service,
        canStart=safe
        and any(r["ws"] for r in roles.values())
        and PYW.is_file()
        and (HERE / "personal.py").is_file(),
    )


def panel_image(role, current):
    """Only the explicitly opened scan area receives a PNG. No URL or arbitrary path."""
    if not current[role]["ui"]:
        return None
    root = root_of(role)
    path = root / "app/napcat/cache/qrcode.png"
    try:
        before = path.stat()
        if path.resolve() != path or before.st_nlink != 1 or before.st_size > 131072:
            return None
        with path.open("rb") as stream:
            data = stream.read(131073)
        after = path.stat()
        if (
            before.st_mtime_ns != after.st_mtime_ns
            or len(data) != before.st_size
            or not data.startswith(b"\x89PNG\r\n\x1a\n")
            or len(data) < 32
            or not data.endswith(b"IEND\xaeB`\x82")
        ):
            return None
        width, height = struct.unpack_from(">II", data, 16)
        if width != height or not 21 <= width <= 1024 or not snapshot()[role]["ui"]:
            return None
        return base64.b64encode(data).decode("ascii")
    except OSError:
        return None


def launch(role):
    args = [PYW, "-I", "-B", HERE / "managed_napcat.py", role]
    subprocess.Popen(
        args,
        cwd=HERE,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        close_fds=True,
    )


def request_path(role):
    ops = root_of(role) / "operations"
    report_file = max(ops.glob("session-*.json"), key=lambda f: f.stat().st_mtime_ns)
    if not re.fullmatch(r"session-[0-9a-f-]{8,50}\.json", report_file.name):
        raise RuntimeError()
    report = json.loads(report_file.read_text(encoding="utf-8-sig"))
    stop = ops / ("stop-" + report_file.stem[8:] + ".request")
    if str(stop) != report.get("stop_request_path") or stop.exists():
        raise RuntimeError()
    return stop


def restart_waiting(role):
    # Only a user-confirmed reissue for a supervised, unlogged session. No PID termination.
    stop = request_path(role)
    if not snapshot()[role]["renew"]:
        raise RuntimeError()
    with stop.open("x", encoding="ascii") as handle:
        handle.write("refresh")
    for _ in range(75):
        time.sleep(0.12)
        if snapshot()[role]["launch"]:
            (root_of(role) / "operations/qr-only.request").write_text("qr", encoding="ascii")
            launch(role)
            return
    raise Invalid("retryTimeout")


def catalog(refresh=False):
    bots = directory.bot_catalog(Path(PROFILE["orca"]), HOME, [], refresh)
    protected = set(PROFILE.get("privateTargets", []))
    return [dict(bot, group=False) if bot["id"] in protected else bot for bot in bots]


def policy():
    return access.read(HOME, "")


def view(result):
    data = policy()
    result["stability"] = stability.overview(HOME)
    result["policy"], result["owner"], result["bots"] = data, OWNER, catalog()
    result["requests"] = access.pending(HOME, data, OWNER)
    try:
        live = json.loads((HOME / "runtime.json").read_text(encoding="utf8"))
    except (FileNotFoundError, ValueError):
        live = {}
    file = HOME / "labels.json"
    labels = json.loads(file.read_text(encoding="utf8")) if file.exists() else {}
    for k, (number, _, _, _) in ROLES.items():
        result[k].update(
            number=number,
            alias=access.tidy(labels.get(k), 24),
            nickname=access.tidy(live.get("names", {}).get(k)),
            canStop=result[k]["supervised"]
            and not result[k]["conflict"]
            and not result["service"].get("live")
            and not result["poolBusy"],
        )
    return result


def configure(payload, current):
    global PROFILE, ROLES
    action = payload["action"]
    if current["service"].get("working"):
        raise Invalid("busy")
    if action == "access":
        with accounts.exclusive(HOME / "policy.lock"):
            original = policy()
            if payload["policy"].get("revision") != original["revision"]:
                raise Invalid("changed")
            new = access.validate(payload["policy"], OWNER, catalog(), {r[0] for r in ROLES.values()})
            new["revision"] += 1
            accounts.atomic(HOME / "access.json", new)
            return
    with accounts.exclusive(HOME / "pool.lock"):
        previous, roles = accounts.load(HOME)
        if previous != PROFILE or PROFILE.get("revision", 0) != payload.get("revision"):
            raise Invalid("changed")
        taken = {r[0] for r in sockets() if r[2] == 2}
        if action == "add" and snapshot()["canAdd"]:
            grants = policy()
            if any(x["id"] == payload["number"] for x in grants["contacts"]) or any(
                m["id"] == payload["number"] for g in grants["groups"] for m in g["members"]
            ):
                raise Invalid("duplicate")
            role = accounts.append(HOME, PROFILE, payload["number"], taken, payload.get("ports"))
        elif action == "ports" and payload.get("key") in ROLES and snapshot()[payload["key"]]["launch"]:
            accounts.change(HOME, PROFILE, payload["key"], payload["ports"], taken)
        else:
            raise Invalid("busy")
        PROFILE, ROLES = accounts.load(HOME)
        if action == "add" and snapshot()[role]["launch"]:
            launch(role)
    return


def report_version(role):
    ops = root_of(role) / "operations"
    last = max(ops.glob("session-*.json"), key=lambda p: p.stat().st_mtime_ns)
    return int(json.loads(last.read_text(encoding="utf8")).get("protocol", 1))


def perform(action, payload=None, *, automatic=False):
    global PROFILE, ROLES
    current = snapshot()
    if action == "status":
        return current
    if action in ("options", "watch", "testAlert"):
        stability.manage(HOME, action, payload or {})
        return current
    if action == "label" and payload.get("key") in ROLES:
        with accounts.exclusive(HOME / "labels.lock"):
            path = HOME / "labels.json"
            labels = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
            labels[payload["key"]] = access.tidy(payload["name"], 24)
            accounts.atomic(path, labels)
        return current
    if action in ("access", "add", "ports"):
        configure(payload, current)
        return snapshot()
    if action == "base":
        with accounts.exclusive(HOME / "pool.lock"):
            profile, _ = accounts.load(HOME)
            if profile.get("revision", 0) != payload["revision"]:
                raise Invalid("changed")
            accounts.ports(payload["ports"], set(profile["reserved"]))
            profile["base"] = payload["ports"]
            accounts.commit(HOME, profile)
            PROFILE, ROLES = accounts.load(HOME)
        return snapshot()
    if action == "bots":
        catalog(True)
        return current
    if action == "lookup":
        if payload["key"] not in current["service"].get("online", []):
            raise Invalid("offline")
        current["choices"] = directory.request(
            HOME, payload["key"], payload["kind"], payload.get("group", ""), payload.get("query", "")
        )
        return current
    if action == "stop":
        service = telemetry()
        if not service.get("live") or service["working"]:
            raise Invalid("busy")
        if not automatic:
            stability.intent(HOME, False)
        accounts.atomic(HOME / "stop.request", service["pid"])
    elif action == "start" and current["canStart"]:
        access.validate(policy(), OWNER, catalog(), {r[0] for r in ROLES.values()})
        if not automatic:
            stability.intent(HOME, True)
        subprocess.Popen(
            [PYW, "-I", "-B", HERE / "personal.py"],
            cwd=HERE,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
            close_fds=True,
        )
    elif action in ("launch", "scan", "retry", "halt"):
        role = payload["key"]
        if role not in ROLES:
            raise Invalid("invalid")
        if action == "launch" and current[role]["launch"]:
            if not automatic:
                stability.slot_intent(HOME, role, True)
            launch(role)
        elif action == "scan":
            current["png"] = panel_image(role, current)
        elif action == "retry":
            restart_waiting(role)
        elif action == "halt" and not current["service"].get("live") and current[role]["supervised"]:
            path = request_path(role)
            if not view(snapshot())[role]["canStop"]:
                raise Invalid("busy")
            stability.slot_intent(HOME, role, False)
            with path.open("x", encoding="ascii") as request:
                request.write("stop" if report_version(role) >= 2 else "switch-owner")
        else:
            raise Invalid("busy")
    else:
        raise Invalid("busy")
    return current


if __name__ == "__main__":
    try:
        if sys.argv[1] == "panel":
            params = json.loads(sys.stdin.buffer.read(131073).decode("utf8"))
            data = view(perform(params["action"], params))
        elif sys.argv[1] in ("start", "stop", "status"):
            data = perform(sys.argv[1])
        else:
            raise Invalid("invalid")
        print(json.dumps(dict(ok=True, data=data)))
    except Invalid as exc:
        print(json.dumps(dict(ok=False, reason=str(exc))))
    except Exception:
        print('{"ok":false,"reason":"busy"}')
