"""User-session watcher. Never asks for account information or reads message data."""

import json
import os
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("ONEBOT_FLEET_DATA", str(HERE.parents[2] / "control"))
import desktop as d  # noqa: E402 - isolated runtime path is configured above
import stability as st  # noqa: E402 - isolated runtime path is configured above

HOME = d.HOME
SIGNALS = HOME / "signals"
SYSTEM = Path(os.environ["SystemRoot"]) / "System32"


def orca_open():
    cli = Path(d.PROFILE["orca"])
    desktop = cli.parents[2] / "Orca.exe"
    rows = subprocess.run(
        [str(SYSTEM / "tasklist.exe"), "/NH", "/FO", "CSV", "/FI", "IMAGENAME eq Orca.exe"],
        timeout=8,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ).stdout.splitlines()
    for row in rows:
        fields = row.split(b'",')
        if len(fields) < 2 or fields[0].lower() != b'"orca.exe':
            continue
        raw = fields[1].strip(b'"')
        if raw.isdigit() and d.process_path(int(raw)) == desktop:
            return True
    return False


def approved():
    result = subprocess.run(
        [d.PROFILE["orca"], "plugin", "list", "--environment", "local", "--json"],
        timeout=12,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    if result.returncode:
        return None
    entries = json.loads(result.stdout)["result"]["plugins"]
    return any(
        e["pluginKey"] == "local.onebot-fleet"
        and not e.get("needsReconsent")
        and e["status"] in ("running", "idle")
        for e in entries
    )


def fallback(now, desktop):
    if not SIGNALS.is_dir():
        return
    for path in SIGNALS.glob("*.json"):
        if now - path.stat().st_mtime < 12:
            continue
        claimed = path.with_suffix(".native")
        try:
            path.rename(claimed)
        except OSError:
            continue
        try:
            item = st.load(claimed, {})
            if desktop and 0 <= now - item["at"] < 150:
                subprocess.Popen(
                    [
                        str(st.PS),
                        "-NoProfile",
                        "-NonInteractive",
                        "-WindowStyle",
                        "Hidden",
                        "-File",
                        str(HERE / "desktop.ps1"),
                        "notify",
                        str(item["code"]),
                        str(int(item["port"])),
                    ],
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    stdout=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        finally:
            claimed.unlink(missing_ok=True)


def loop():
    last = st.load(HOME / "monitor.json", {})
    policy = st.Policy(last)
    permitted = False
    next_check = 0
    boot_until = 0
    previous = None
    while True:
        now = time.time()
        try:
            cfg = st.prefs(HOME)
            if (HOME / "monitor.stop").exists():
                return
            if not orca_open():
                if not cfg["auto"]:
                    return
                next_check = 0
                permitted = False
                time.sleep(10)
                continue
            if now >= next_check:
                result = approved()
                if result is False:
                    return
                if result is None:
                    time.sleep(8)
                    continue
                if not permitted and cfg["auto"]:
                    boot_until = now + 60
                permitted = True
                next_check = now + 45
            d.PROFILE, d.ROLES = d.accounts.load(HOME)
            snap = d.snapshot()
            commands, alerts = policy.tick(now, snap, cfg, boot=now < boot_until)
            if (
                previous is not None
                and previous != snap["service"].get("uncertain", 0)
                and snap["service"].get("uncertain", 0) > 0
            ):
                alerts.append(("gateway", "delivery"))
            previous = snap["service"].get("uncertain", 0)
            test = HOME / "test-alert.json"
            if test.exists():
                if now - test.stat().st_mtime < 90:
                    alerts.append(("gateway", "test"))
                test.unlink(missing_ok=True)
            if cfg["desktop"]:
                for key, reason in alerts:
                    policy.last = st.emit(
                        HOME, key, reason, d.PORT if key == "gateway" else snap[key]["port"], now
                    )
            fallback(now, cfg["desktop"])
            st_state = dict(
                at=now,
                last=policy.last,
                problems=policy.problems,
                faults=[k for k, v in policy.problems.items() if v.get("notified")],
                attempts={k: v["attempts"] for k, v in policy.problems.items() if v["attempts"]},
            )
            d.accounts.atomic(HOME / "monitor.json", st_state)
            for key in commands:
                latest = st.prefs(HOME)
                if latest != cfg or latest["paused"] or not d.policy().get("bot"):
                    break
                if key == "gateway":
                    d.perform("start", automatic=True)
                else:
                    d.perform("launch", dict(key=key), automatic=True)
        except Exception as exc:
            with suppress(OSError):
                d.accounts.atomic(HOME / "monitor-error.json", dict(at=time.time(), kind=type(exc).__name__))
        time.sleep(6)


if __name__ == "__main__":
    with suppress(OSError):
        with d.accounts.exclusive(HOME / "monitor.lock"):
            loop()
