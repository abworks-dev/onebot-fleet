"""Local supervision policy. No network endpoints, QQ identifiers or message contents."""

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import accounts

HERE = Path(__file__).resolve().parent
PS = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
DEFAULT = dict(auto=False, recover=True, desktop=True, paused=True, disabled=[])
OPTIONS = ("auto", "recover", "desktop")
DELAYS = (8, 30, 120)


def load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except FileNotFoundError:
        return default


def prefs(home):
    data = load(home / "options.json", {})
    return {**DEFAULT, **data}


def overview(home):
    cfg = prefs(home)
    state = load(home / "monitor.json", {})
    return dict(
        **{k: bool(cfg[k]) for k in OPTIONS},
        paused=bool(cfg["paused"]),
        watching=0 <= time.time() - state.get("at", 0) < 35,
        last=state.get("last"),
        faults=state.get("faults", []),
        attempts=state.get("attempts", {}),
    )


def update(home, edit):
    with accounts.exclusive(home / "preferences.lock"):
        cfg = prefs(home)
        edit(cfg)
        accounts.atomic(home / "options.json", cfg)


def intent(home, run):
    update(home, lambda cfg: cfg.update(paused=not run))
    if run and not overview(home)["watching"]:
        start_monitor(home)


def slot_intent(home, role, run):
    def apply(cfg):
        stopped = set(cfg["disabled"])
        if run:
            stopped.discard(role)
        else:
            stopped.add(role)
        cfg["disabled"] = sorted(stopped)

    update(home, apply)


def startup(home, enable):
    if home.resolve() != Path(os.environ["LOCALAPPDATA"]).resolve() / "OneBotFleet/control":
        raise accounts.Invalid("startup")
    program = Path(sys.executable).with_name("pythonw.exe")
    link = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup/OneBot Fleet.lnk"
    args = [
        str(PS),
        "-NoProfile",
        "-NonInteractive",
        "-WindowStyle",
        "Hidden",
        "-File",
        str(HERE / "desktop.ps1"),
        "enable" if enable else "disable",
        str(program),
        str(link),
    ]
    result = subprocess.run(
        args,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=15,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if result.returncode or link.is_file() != enable:
        raise accounts.Invalid("startup")


def start_monitor(home):
    subprocess.Popen(
        [str(Path(sys.executable).with_name("pythonw.exe")), "-I", "-B", str(HERE / "watch.py")],
        cwd=HERE,
        creationflags=subprocess.CREATE_NO_WINDOW,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def manage(home, action, payload):
    if action == "options":
        if any(type(payload.get(k)) is not bool for k in OPTIONS):
            raise accounts.Invalid("invalid")
        options = {k: payload[k] for k in OPTIONS}
        before = prefs(home)
        if before["auto"] or options["auto"]:
            startup(home, options["auto"])
        try:
            update(home, lambda cfg: cfg.update(options))
        except Exception:
            if before["auto"] != options["auto"]:
                startup(home, before["auto"])
            raise
    if action == "testAlert":
        if not prefs(home)["desktop"]:
            raise accounts.Invalid("invalid")
        accounts.atomic(home / "test-alert.json", dict(id=uuid.uuid4().hex, at=time.time()))
    if not overview(home)["watching"] and (action == "testAlert" or (home / "options.json").exists()):
        start_monitor(home)


def problem(row, live, online):
    if row.get("conflict"):
        return "conflict"
    if not row.get("running"):
        return "stopped"
    if row.get("ui") or row.get("stale") or row.get("loginPhase") in ("duplicate", "expired", "qr"):
        return "login"
    if not row.get("ws"):
        return "waiting"
    if live and not online:
        return "offline"
    return None


class Policy:
    def __init__(self, state=None):
        self.problems = (state or {}).get("problems", {})
        self.last = (state or {}).get("last")

    def tick(self, now, s, cfg, boot=False):
        """At most one start per cycle. Never relaunch a live, conflicting or QR-waiting client."""
        sv = s["service"]
        muted = set(cfg.get("disabled", []))
        if cfg["paused"]:
            self.problems.clear()
            return [], []
        issues = {}
        jobs = []
        alerts = []
        can_retry = cfg["recover"] or (boot and cfg["auto"])
        blocked = s["conflict"] or not s["ledgers"]
        for key in s["order"]:
            if key in muted:
                continue
            row = s[key]
            issue = problem(row, sv.get("live"), key in sv.get("online", []))
            if issue:
                issues[key] = issue
        if blocked:
            issues["gateway"] = "conflict"
        elif sv.get("stage") in ("held", "pending", "conflict") or sv.get("policyError"):
            issues["gateway"] = "held"
        elif not sv.get("live") and s["canStart"]:
            issues["gateway"] = "stopped"
        elif not sv.get("live") and s["poolBusy"]:
            issues["gateway"] = "stalled"
        elif sv.get("live") and not sv.get("subscribed"):
            issues["gateway"] = "offline"
        for key in list(self.problems):
            if key in issues:
                continue
            info = self.problems[key]
            if key in muted:
                del self.problems[key]
                continue
            healthy = (
                (sv.get("live") and sv.get("subscribed")) if key == "gateway" else key in sv.get("online", [])
            )
            if not healthy:
                continue
            info.setdefault("healthySince", now)
            if now - info["healthySince"] >= 10:
                if info.get("notified"):
                    alerts.append((key, "restored"))
                del self.problems[key]
        for key, issue in issues.items():
            info = self.problems.setdefault(key, dict(since=now, attempts=0, next=now + DELAYS[0]))
            info.pop("healthySince", None)
            info["reason"] = issue
            actions = info["attempts"]
            can_start = s["canStart"] if key == "gateway" else s[key]["launch"]
            if (
                issue == "stopped"
                and not blocked
                and can_retry
                and can_start
                and not jobs
                and actions < len(DELAYS)
                and (now >= info["next"] or (boot and not actions))
            ):
                jobs.append(key)
                info["attempts"] += 1
                info["next"] = now + DELAYS[min(actions + 1, len(DELAYS) - 1)]
            reason = "exhausted" if issue == "stopped" and actions >= len(DELAYS) else issue
            if now - info["since"] >= 18 and (
                not info.get("notified") or (reason in ("login", "exhausted") and info["notified"] != reason)
            ):
                info["notified"] = reason
                alerts.append((key, reason))
        return jobs, alerts


def emit(home, key, why, port, now):
    record = dict(id=uuid.uuid4().hex, code=why, port=int(port), at=now)
    events = home / "signals"
    events.mkdir(exist_ok=True)
    accounts.atomic(events / (record["id"] + ".json"), record)
    return record
