"""Gateway admission invariants under cancellation, failure and scheduler shutdown."""

from __future__ import annotations

import asyncio
import json
import random
from collections import Counter

import pytest

from rincode.config.schema import GatewayConfig
from rincode.spine import (
    AdmissionLimits,
    BusyPolicy,
    ChatType,
    Origin,
    OriginPools,
    Scheduler,
    SchedulerOverloadedError,
    Source,
    TurnOutcome,
    TurnRequest,
    Usage,
)
from rincode.spine.scheduler import SchedulerDrainingError


def _request(cid="a", *, origin=Origin.USER, busy=BusyPolicy.APPEND, text="private-text"):
    return TurnRequest(
        origin=origin,
        source=Source(channel="test", chat_id="private-chat", sender_id="private-id", chat_type=ChatType.DM),
        conversation=cid,
        text=text,
        busy=busy,
    )


class Held:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.visits = []
        self.events = []

    async def run(self, req, emit, drain):
        self.visits.append((req, drain))
        self.started.set()
        await self.release.wait()
        if req.text == "fail":
            raise LookupError("test failure")
        return TurnOutcome(usage=Usage(0, 0, 0), explicit_reply=False)

    async def sink(self, event):
        self.events.append(event)

    def scheduler(self, user=2, system=2, conversation=2):
        return Scheduler(self, OriginPools(1, 1), self.sink, limits=AdmissionLimits(user, system, conversation))


def _outstanding(scheduler):
    return scheduler.admission_snapshot()["outstanding"]


def _empty(scheduler):
    assert _outstanding(scheduler) == {"user": 0, "system": 0}
    assert scheduler.admission_snapshot()["lanes"] == 0
    assert not scheduler._admission._by_conversation


@pytest.mark.parametrize("field", ["user", "system", "conversation"])
@pytest.mark.parametrize("bad", [0, -1, 1.2, True])
def test_invalid_capacity_is_a_configuration_error(field, bad):
    with pytest.raises(ValueError):
        AdmissionLimits(**{field: bad})
    with pytest.raises(ValueError):
        GatewayConfig(**{f"max_{field}_outstanding": bad})


def test_gateway_aliases_and_pool_validation():
    preset = AdmissionLimits()
    cfg = GatewayConfig()
    assert (cfg.max_user_outstanding, cfg.max_system_outstanding, cfg.max_conversation_outstanding) == (
        preset.user,
        preset.system,
        preset.conversation,
    )
    custom = GatewayConfig(maxUserOutstanding=5, maxSystemOutstanding=3, maxConversationOutstanding=1)
    assert (custom.max_user_outstanding, custom.max_system_outstanding, custom.max_conversation_outstanding) == (
        5,
        3,
        1,
    )
    for key in ("userPool", "systemPool"):
        with pytest.raises(ValueError):
            GatewayConfig(**{key: 0})


async def test_saturated_pools_do_not_borrow_and_rejected_ids_never_allocate_lanes():
    runner = Held()
    scheduler = runner.scheduler(user=1)
    system = scheduler.submit(_request("private-system", origin=Origin.CRON))
    second = scheduler.submit(_request("also-private", origin=Origin.SUBAGENT))
    with pytest.raises(SchedulerOverloadedError, match="system"):
        scheduler.submit(_request("another", origin=Origin.CRON))
    user = scheduler.submit(_request("private-user"))
    for i in range(1000):
        with pytest.raises(SchedulerOverloadedError, match="user") as failure:
            scheduler.submit(_request(f"private-{i}"))
        assert "private" not in str(failure.value)
    await runner.started.wait()
    state = scheduler.admission_snapshot()
    assert state["lanes"] == 3
    assert state["accepted"] == state["outstanding"] == {"user": 1, "system": 2}
    assert state["rejected"] == {"user": 1000, "system": 1, "conversation": 0}
    assert "private" not in json.dumps(state)
    state["outstanding"]["user"] = 900
    assert _outstanding(scheduler)["user"] == 1
    runner.release.set()
    assert all(await asyncio.gather(*(h.result() for h in (system, second, user))))
    assert len(runner.events) == 6
    await scheduler.shutdown(0)
    _empty(scheduler)


@pytest.mark.parametrize("policy", list(BusyPolicy))
async def test_conversation_rejection_cannot_preempt_or_merge(policy):
    runner = Held()
    scheduler = runner.scheduler(conversation=1)
    host = scheduler.submit(_request())
    await runner.started.wait()
    with pytest.raises(SchedulerOverloadedError, match="conversation"):
        scheduler.submit(_request(busy=policy))
    assert runner.visits[0][1]() == []
    assert scheduler.admission_snapshot()["accepted"]["user"] == 1
    other = scheduler.submit(_request("other"))
    runner.release.set()
    assert await host.result() is not None and await other.result() is not None
    assert len(runner.visits) == 2
    await scheduler.shutdown(0)
    _empty(scheduler)


@pytest.mark.parametrize("policy", [BusyPolicy.APPEND, BusyPolicy.INJECT])
async def test_pending_cancellation_returns_a_slot_synchronously(policy):
    runner = Held()
    scheduler = runner.scheduler()
    host = scheduler.submit(_request())
    await runner.started.wait()
    pending = scheduler.submit(_request(busy=policy))
    pending.cancel()
    pending.cancel()
    assert _outstanding(scheduler)["user"] == 1
    replacement = scheduler.submit(_request(busy=policy))
    assert _outstanding(scheduler)["user"] == 2 and await pending.result() is None
    assert scheduler.cancel_conversation("a") == 2
    assert await host.result() is None
    assert await replacement.result() is None
    await scheduler.shutdown(0)
    _empty(scheduler)


@pytest.mark.parametrize("end", ["success", "fail", "stop", "shutdown"])
async def test_drained_inject_keeps_its_own_capacity_until_resolution(end):
    runner = Held()
    scheduler = runner.scheduler()
    host = scheduler.submit(_request(origin=Origin.CRON, text=end))
    await runner.started.wait()
    merged = scheduler.submit(_request(busy=BusyPolicy.INJECT))
    assert len(runner.visits[0][1]()) == 1
    merged.cancel()
    assert _outstanding(scheduler) == {"user": 1, "system": 1}
    with pytest.raises(SchedulerOverloadedError, match="conversation"):
        scheduler.submit(_request())
    if end == "shutdown":
        await scheduler.shutdown(0)
    elif end == "stop":
        host.cancel()
    else:
        runner.release.set()
    left, right = await asyncio.gather(host.result(), merged.result())
    assert left is right and (left is not None) == (end == "success")
    await scheduler.shutdown(0)
    _empty(scheduler)


async def test_undrained_inject_fallback_counts_once_and_interrupt_releases_the_old_slot():
    runner = Held()
    scheduler = runner.scheduler(user=3, conversation=3)
    host = scheduler.submit(_request())
    await runner.started.wait()
    fallback = scheduler.submit(_request(busy=BusyPolicy.INJECT, text="fallback"))
    interrupt = scheduler.submit(_request(busy=BusyPolicy.INTERRUPT, text="interrupt"))
    assert await host.result() is None
    assert _outstanding(scheduler) == {"user": 2, "system": 0}
    runner.release.set()
    assert (await fallback.result()) and (await interrupt.result())
    assert [r.text for r, _ in runner.visits] == ["private-text", "interrupt", "fallback"]
    await scheduler.shutdown(0)
    assert scheduler.admission_snapshot()["accepted"]["user"] == 3
    _empty(scheduler)


async def test_no_leak_across_cancel_before_worker_reuse_and_shutdown_seal():
    runner = Held()
    scheduler = runner.scheduler(user=1)
    for i in range(300):
        handle = scheduler.submit(_request(str(i)))
        handle.cancel()
        assert await handle.result() is None
        assert scheduler.admission_snapshot()["lanes"] == 0
    assert not runner.events
    await scheduler.shutdown(0)
    with pytest.raises(SchedulerDrainingError):
        scheduler.submit(_request())
    assert not sum(scheduler.admission_snapshot()["rejected"].values())
    _empty(scheduler)


@pytest.mark.parametrize("seed", [13, 41, 97])
async def test_interleaved_burst_accounting_matches_caller_handles(seed):
    rng = random.Random(seed)
    runner = Held()
    scheduler = runner.scheduler(user=13, system=7, conversation=4)
    handles = []
    accepted = Counter()
    rejected = Counter()
    for _ in range(600):
        cid = str(rng.randrange(12))
        action = rng.randrange(10)
        if action < 6:
            origin = rng.choice(list(Origin))
            policy = rng.choice(list(BusyPolicy)) if origin is Origin.USER else BusyPolicy.APPEND
            try:
                handle = scheduler.submit(_request(cid, origin=origin, busy=policy))
            except SchedulerOverloadedError as exc:
                rejected[exc.scope] += 1
            else:
                pool = "user" if origin is Origin.USER else "system"
                handles.append((pool, handle))
                accepted[pool] += 1
        elif action == 6 and handles:
            rng.choice(handles)[1].cancel()
        elif action == 7:
            scheduler.cancel_conversation(cid)
        elif action == 8 and runner.visits:
            runner.visits[-1][1]()
        else:
            await asyncio.sleep(0)
        active = Counter(pool for pool, h in handles if not h._fut.done())
        assert active["user"] <= 13 and active["system"] <= 7
        assert _outstanding(scheduler) == {"user": active["user"], "system": active["system"]}
    await scheduler.shutdown(0)
    assert all(h._fut.done() for _, h in handles)
    assert Counter(scheduler.admission_snapshot()["rejected"]) == rejected
    assert Counter(scheduler.admission_snapshot()["accepted"]) == accepted
    _empty(scheduler)


async def test_worker_creation_failure_rolls_back_capacity_and_does_not_redeliver(monkeypatch):
    runner = Held()
    scheduler = runner.scheduler(user=1)
    loop = asyncio.get_running_loop()

    def broken(*args, **kwargs):
        raise RuntimeError("unavailable")

    with monkeypatch.context() as scoped:
        scoped.setattr(loop, "create_task", broken)
        with pytest.raises(RuntimeError, match="unavailable"):
            scheduler.submit(_request(text="not accepted"))
    _empty(scheduler)
    assert scheduler.admission_snapshot()["accepted"]["user"] == 0
    runner.release.set()
    assert await scheduler.submit(_request(text="second")).result() is not None
    assert [r.text for r, _ in runner.visits] == ["second"]
    await scheduler.shutdown(0)
    _empty(scheduler)


async def test_batch_draining_retires_each_empty_lane_without_invalidating_the_iterator():
    runner = Held()
    scheduler = runner.scheduler(user=32)
    handles = [scheduler.submit(_request(str(i))) for i in range(32)]
    for i in range(0, 32, 2):
        assert scheduler.cancel_conversation(str(i)) == 1
    assert scheduler.admission_snapshot()["lanes"] == 16
    await scheduler.shutdown(0)
    assert not any(await asyncio.gather(*(handle.result() for handle in handles)))
    _empty(scheduler)
