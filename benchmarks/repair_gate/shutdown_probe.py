"""Deterministic local shutdown at the gap between checking and posting.

Run from the task's project root in a trusted Python 3.12 environment with
RinCode and lark-oapi installed. No SDK client or network connection is created.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import inspect
import json
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

SOURCE = "rincode/channels/adapters/feishu/channel.py"


def callback():
    path = Path(SOURCE).resolve(strict=True)
    spec = importlib.util.spec_from_file_location("_shutdown_candidate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    target = module.FeishuChannel._on_message_sync
    if Path(target.__code__.co_filename).resolve() != path:
        raise RuntimeError("Unexpected module")
    return target


def observe(target) -> dict:
    loop = asyncio.new_event_loop()
    ready = Event()
    created = []

    def run_loop():
        try:
            loop.call_soon(ready.set)
            loop.run_forever()
        finally:
            loop.close()

    thread = Thread(target=run_loop, daemon=True)
    thread.start()

    async def message():
        raise AssertionError("A closed loop must not execute this message")

    def create_message(_):
        if created or not loop.is_running():
            raise AssertionError("Expected one message created while the loop was running")
        created.append(message())
        # Sync point after the channel's is_running() and before the real asyncio submission.
        loop.call_soon_threadsafe(loop.stop)
        thread.join(4)
        if thread.is_alive() or not loop.is_closed():
            raise AssertionError("Loop did not close")
        return created[0]

    try:
        if not ready.wait(4):
            raise AssertionError("Loop did not start")
        channel = SimpleNamespace(_running=True, _loop=loop, _on_message=create_message)
        error = None
        try:
            target(channel, object())
        except RuntimeError as exc:
            if str(exc) != "Event loop is closed":
                raise
            error = str(exc)
        if len(created) != 1 or not loop.is_closed():
            raise AssertionError("The shutdown window was not reached")
        return {"exception": error, "coroutine": inspect.getcoroutinestate(created[0])}
    finally:
        # Observe first. The driver then releases even a candidate's abandoned coroutine.
        for coro in created:
            coro.close()
        if thread.is_alive():
            try:
                loop.call_soon_threadsafe(loop.stop)
            except RuntimeError:
                if not loop.is_closed():
                    raise
            thread.join(4)
        if thread.is_alive():
            raise AssertionError("Loop worker still running")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("criterion", choices=["observe", "exception", "cleanup"])
    criterion = parser.parse_args().criterion
    result = observe(callback())
    print(json.dumps(result))
    if criterion == "observe":
        return 0
    if result["exception"] or (criterion == "cleanup" and result["coroutine"] != inspect.CORO_CLOSED):
        print("shutdown check failed")
        return 1
    print("shutdown check passed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        # Setup errors must not be counted as the intended behavior failure.
        print("Unexpected shutdown check error:", type(exc).__name__)
        raise SystemExit(2) from exc
