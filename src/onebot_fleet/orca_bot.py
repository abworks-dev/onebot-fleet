"""Local-only Orca Bot text adapter. Configuration validation never contacts a host."""

import argparse
import asyncio
import json
import os
import sqlite3
import time
from contextlib import suppress
from pathlib import Path
from weakref import WeakValueDictionary

from .gateway_client import GatewayClient, GatewayError
from .orca_bot_cli import OrcaCLI, OrcaError, Refused
from .orca_bot_config import OrcaConfig
from .orca_bot_store import OrcaStore


class Adapter:
    def __init__(self, config, client, store, cli):
        self.config = config
        self.client = client
        self.store = store
        self.cli = cli

    async def _check(self, event, expected="running"):
        key = event["task_id"]
        row = await self.client.task(key)
        if (
            row["status"] != expected
            or row.get("expires_at") != event["expires_at"]
            or time.time() >= event["expires_at"]
        ):
            raise GatewayError()
        # GET does not re-evaluate the original admission revision. A duplicate
        # running transition does, including after pause followed by allow.
        result = await self.client.status(key, "running")
        if result["status"] != "running" or time.time() >= event["expires_at"]:
            raise GatewayError()

    async def _chat(self, event, bot):
        key = event["task_id"]
        app, session = self.config.app, event["session_id"]
        if self.store.blocked(app, bot, session):
            raise Refused()
        workspace = await self.cli.workspace(bot)
        chat = self.store.lookup(app, workspace, bot, session)
        before = await self.cli.chats(bot)
        if chat is None:
            await self._check(event)
            self.store.update(key, workspace=workspace, host="launching")
            chat = await self.cli.launch(workspace)
            if chat in before:
                raise OrcaError()
            await self.cli.verify(bot, workspace, chat)
            self.store.bind(key, workspace, chat)
        else:
            await self.cli.verify(bot, workspace, chat, before)
            self.store.update(key, workspace=workspace, chat=chat)
        return workspace, chat

    async def _turn(self, event, bot):
        key = event["task_id"]
        workspace, chat = await self._chat(event, bot)
        await self._check(event)
        self.store.update(key, host="sending")
        request, prompt, marker = await self.cli.send(chat, event["message"]["text"])
        self.store.update(key, host="waiting", request=request)
        while not await self.cli.wait(chat, request):
            await self._check(event)
            await asyncio.sleep(0.25)
        await self._check(event)
        await self.cli.verify(bot, workspace, chat)
        text = await self.cli.read(chat, prompt, marker)
        self.store.update(key, host="completed")
        return text

    async def _deliver(self, event, text):
        key = event["task_id"]
        await self._check(event)
        self.store.update(key, delivery="sending")
        receipt = await self.client.reply(key, text)
        for _ in range(3):
            if receipt["status"] not in ("pending", "sending"):
                break
            await asyncio.sleep(0.3)
            receipt = await self.client.delivery(key)
        state = receipt["status"]
        if state == "sent":
            self.store.update(key, delivery="sent", message_id=receipt["message_id"])
            result = await self.client.status(key, "completed", "host_completed_onebot_ack")
            if result["status"] != "completed":
                raise GatewayError()
            self.store.update(key, state="completed")
        elif state == "failed":
            self.store.update(key, delivery="failed", state="failed")
        else:
            self.store.update(key, delivery="uncertain", state="uncertain")

    async def handle(self, event):
        key = event["event_id"]
        route = self.config.authorize(event)
        if not route:
            with suppress(GatewayError):
                await self.client.cancel(key)
            return
        if not self.store.claim(self.config.app, event, route.bot):
            return
        try:
            async with asyncio.timeout(min(600, event["expires_at"] - time.time())):
                if time.time() >= event["expires_at"] or (await self.client.ack(key))["status"] != "accepted":
                    raise GatewayError()
                await self._check(event, "accepted")
                try:
                    text = await self._turn(event, route.bot)
                except Refused:
                    self.store.update(key, host="failed", state="failed")
                    await self.client.status(key, "failed", "host_refused")
                    return
                await self._deliver(event, text)
        except (TimeoutError, GatewayError, OrcaError, sqlite3.IntegrityError) as exc:
            if isinstance(exc, OrcaError) and exc.operation:
                self.store.update(key, operation=exc.operation)
            self.store.interrupt(key)
            with suppress(GatewayError):
                await self.client.cancel(key)
        except asyncio.CancelledError:
            self.store.interrupt(key)
            with suppress(GatewayError, TimeoutError):
                async with asyncio.timeout(2):
                    await self.client.cancel(key)
            raise
        finally:
            self.store.interrupt(key)

    async def run(self):
        # The gateway serializes dispatch by session. Keep an independent bound
        # and lock here as cancellation can release its slot before a wait ends.
        slots = asyncio.Semaphore(self.config.concurrency)
        locks = WeakValueDictionary()

        async def process(event):
            session = event["session_id"]
            lock = locks.setdefault(session, asyncio.Lock())
            async with lock, slots:
                await self.handle(event)

        delay = 1
        while True:
            try:
                self.config.check_capabilities(await self.client.capabilities())
                async with self.client.events() as events, asyncio.TaskGroup() as tasks:
                    delay = 1
                    active = set()
                    try:
                        async for event in events:
                            # Keep receiving WS control frames while work is waiting
                            # for a local slot. Gateway v1 dispatches at most 32.
                            if len(active) >= 32:
                                with suppress(GatewayError):
                                    await self.client.cancel(event["event_id"])
                                break
                            task = tasks.create_task(process(event))
                            active.add(task)
                            task.add_done_callback(active.discard)
                    except GatewayError:
                        pass
            except GatewayError as exc:
                if exc.status in (401, 403, 409):
                    raise
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)


async def serve(config, client):
    if not config.enabled:
        raise ValueError("Orca Bot disabled")
    with OrcaStore(config.state_path) as store:
        async with client:
            await Adapter(config, client, store, OrcaCLI(config)).run()


def configure(parser):
    sub = parser.add_subparsers(dest="orca_command", required=True)
    for command in ("validate", "serve"):
        sub.add_parser(command).add_argument("--config", required=True, type=Path)


def run(args, parser):
    try:
        config = OrcaConfig.load(args.config)
        client = GatewayClient(config.port, config.token_env, os.environ)
        if args.orca_command == "validate":
            print(json.dumps({"valid": True, "enabled": config.enabled, "routes": len(config.routes)}))
            return
        asyncio.run(serve(config, client))
    except KeyboardInterrupt:
        return
    except (ValueError, RuntimeError, OSError, sqlite3.Error, ExceptionGroup):
        parser.error("Orca Bot unavailable: check enabled policy, credentials, state lock and local services")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    configure(parser)
    run(parser.parse_args(), parser)


if __name__ == "__main__":
    main()
