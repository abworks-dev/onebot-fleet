"""Fleet gateway owner for Windows. No command-line secrets or message logs."""

import asyncio
import json
import logging
import sys
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import personal_runtime as rt

d = rt.d


def managed_value(role):
    """Only for app-created instances, never import an existing NapCat configuration."""
    if role not in d.ROLES:
        raise rt.Conflict()
    account, port, _, _ = d.ROLES[role]
    directory = d.root_of(role)
    file = directory / "app/napcat/config" / ("onebot11_" + account + ".json")
    if (
        directory.parent.name != "instances"
        or directory.name != role
        or not file.is_relative_to(directory)
        or file.resolve() != file
        or file.stat().st_nlink != 1
        or file.stat().st_size > 131072
    ):
        raise rt.Conflict()
    network = json.loads(file.read_text(encoding="utf-8-sig"))["network"]
    (listener,) = network["websocketServers"]
    if (
        listener["port"] != port
        or listener["host"] != "127.0.0.1"
        or listener["enable"] is not True
        or any(network.get(k) for k in ("httpClients", "httpServers", "websocketClients", "httpSseServers"))
    ):
        raise rt.Conflict()
    return listener["token"]


def operator_session(status):
    if not any(row["ws"] for row in rt.available(list(d.sockets())).values()):
        raise rt.Conflict()
    gw, config, policy, bots = rt.current_plan()
    supplied = {d.reference(role): managed_value(role) for role in d.ROLES}
    if status.stopping():
        return "cancelled"
    return asyncio.run(rt.connect(gw, config, supplied, status, policy, bots))


def main():
    logging.disable(logging.CRITICAL)
    if not d.snapshot()["canStart"]:
        return
    with d.accounts.exclusive(d.HOME / "index.lock"):
        if d.ROLES != d.accounts.load(d.HOME)[1]:
            return
        with ExitStack() as stack:
            stack.enter_context(d.accounts.exclusive(d.HOME / "personal.lock"))
            for lock in d.PROFILE.get("exclusiveLocks", []):
                stack.enter_context(d.accounts.exclusive(Path(lock)))
            status = rt.Status(d.HOME)
            # A stop request belongs to one running PID and never survives a fresh start.
            d.accounts.atomic(d.HOME / "stop.request", None)
            status.write("connecting")
            try:
                outcome = operator_session(status)
            except rt.Pending:
                outcome = "pending"
            except rt.Conflict:
                outcome = "conflict"
            except Exception as exc:
                import traceback

                frames = traceback.extract_tb(exc.__traceback__)[-4:]
                status.data["errorKind"] = type(exc).__name__
                status.data["locations"] = [(Path(x.filename).name, x.lineno) for x in frames]
                status.data["winerror"] = getattr(exc, "winerror", None)
                outcome = "failed"
            status.finish(outcome)


if __name__ == "__main__" and len(sys.argv) == 1:
    main()
