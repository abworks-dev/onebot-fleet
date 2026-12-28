"""A new account gets its own workdir. Only immutable program files are shared."""

import ctypes as ct
import os
import subprocess
import sys
import threading
import time
import uuid
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desktop as d


def environment(work, ui, isolated=True):
    keep = (
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "PATH",
        "USERNAME",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "TEMP",
        "TMP",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMDATA",
        "HOMEDRIVE",
        "HOMEPATH",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "OS",
    )
    env = {key: os.environ[key] for key in keep if key in os.environ}
    env.update(NAPCAT_WORKDIR=str(work), NAPCAT_WEBUI_PREFERRED_PORT=str(ui))
    if isolated:
        env["NAPCAT_QQ_DATA_DIR"] = str(work.parent.parent / "qq-data")
    return env


SIGNALS = {
    "NapCat Shell App Loading": "loading",
    "WebUi Local Panel": "admin",
    "等待网络连接": "network",
    "网络已连接": "connected",
    "正在快速登录": "quick",
    "快速登录失败": "fallback",
    "将使用二维码登录方式": "request",
    "请扫描下面的二维码": "issued",
    "二维码已保存到": "saved",
    "二维码已过期": "expired",
    "登录服务已断开": "offline",
    "Login Error": "login_error",
    "已通知主进程登录成功": "signed_in",
    "无法重复登录": "duplicate",
    "Error: ": "error",
}


def classify(stream, phases):
    # Discard all raw logs immediately. Only fixed phase names leave this function.
    markers = [(k.encode("utf8"), v) for k, v in SIGNALS.items()]
    for fragment in iter(lambda: stream.readline(16384), b""):
        for word, phase in markers:
            if word in fragment and phase not in phases:
                phases.append(phase)


def process_group():
    # A private Windows job confines cleanup to this supervisor and its own descendants.
    kernel = d.SYSTEM
    kernel.CreateJobObjectW.restype = ct.c_void_p
    job = ct.c_void_p(kernel.CreateJobObjectW(None, None))
    info = ct.create_string_buffer(144 if ct.sizeof(ct.c_void_p) == 8 else 112)
    ct.c_uint32.from_buffer(info, 16).value = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (
        not job
        or not kernel.SetInformationJobObject(job, 9, ct.byref(info), len(info))
        or not kernel.AssignProcessToJobObject(job, ct.c_void_p(-1))
    ):
        raise OSError("private job unavailable")
    return job


def main(role):
    if role not in d.ROLES or not d.snapshot()[role]["launch"]:
        return
    account, port, ui, _ = d.ROLES[role]
    root = d.root_of(role)
    work = root / "app/napcat"
    ops = root / "operations"
    app = d.binary(role).parent
    guard = Path(d.ROLES[role][3].get("guard", d.PROFILE["guard"]))
    if (
        root.resolve() != root
        or work.resolve() != work
        or not guard.is_file()
        or not (work / "config" / ("onebot11_" + account + ".json")).is_file()
    ):
        return
    with ExitStack() as stack:
        stack.enter_context(d.accounts.exclusive(ops / "supervisor.lock"))
        if d.ROLES[role][3].get("lock"):
            stack.enter_context(d.accounts.exclusive(Path(d.ROLES[role][3]["lock"])))
        if any(row[0] in (port, ui) for row in d.sockets()):
            return
        _job = process_group()
        session = uuid.uuid4().hex
        path = ops / ("session-" + session + ".json")
        stop = ops / ("stop-" + session + ".request")
        start = datetime.now().astimezone()
        request = ops / "qr-only.request"
        request_qr = request.is_file()
        isolated = (root / "qq-data").is_dir() or not any(ops.glob("session-*.json"))
        args = [str(app / "node.exe"), "--require", str(guard), str(app / "index.js")]
        if not request_qr and (not isolated or (root / "qq-data").is_dir()):
            args.extend(["-q", account])
        if isolated:
            (root / "qq-data").mkdir(exist_ok=True)
        proc = subprocess.Popen(
            args,
            cwd=root / "app",
            env=environment(work, ui, isolated),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW,
            close_fds=True,
        )
        phases = []
        threading.Thread(target=classify, args=(proc.stdout, phases), daemon=True).start()
        if request_qr:
            request.unlink(missing_ok=True)
        report = dict(
            protocol=3,
            status="running",
            supervisor_pid=os.getpid(),
            runtime_pid=proc.pid,
            runtime_started_at=start.isoformat(),
            stop_request_path=str(stop),
            qr_or_interactive_login_requested=False,
            phases=[],
            isolated=isolated,
        )
        d.accounts.atomic(path, report)
        image = work / "cache/qrcode.png"
        while proc.poll() is None:
            if report["phases"] != phases:
                report["phases"] = phases.copy()
                report["login_confirmed_from_log"] = "signed_in" in phases
                d.accounts.atomic(path, report)
            if (
                not report["qr_or_interactive_login_requested"]
                and image.exists()
                and image.stat().st_mtime >= start.timestamp()
            ):
                report["qr_or_interactive_login_requested"] = True
                d.accounts.atomic(path, report)
            if stop.exists():
                rows = list(d.sockets())
                if not any(r[0] == port for r in rows):
                    break
                if (
                    stop.read_text(encoding="ascii") == "stop"
                    and not any(r[0] == port and r[2] == 5 for r in rows)
                    and not d.busy(d.HOME / "personal.lock")
                ):
                    break
            time.sleep(0.3)
        report["status"] = "stopped"
        d.accounts.atomic(path, report)
        # The private job's last handle closes automatically on supervisor exit.


if __name__ == "__main__" and len(sys.argv) == 2:
    main(sys.argv[1])
