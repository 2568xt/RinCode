"""Compare bounded and unlimited Scheduler admission, independent of any provider.

A held runner occupies the slots. A single burst contains a hot conversation,
distinct user conversations, and both system origins. Measure Python allocations
after submission, before yielding to the workers. This is not an RSS or QPS test.
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import tracemalloc
from collections import Counter

from rincode.spine import ChatType, Origin, OriginPools, Scheduler, Source, TurnOutcome, TurnRequest, Usage


class _HeldRunner:
    def __init__(self):
        self.gate = asyncio.Event()
        self.started = Counter()

    async def run(self, req, emit, drain) -> TurnOutcome:
        self.started["user" if req.origin is Origin.USER else "system"] += 1
        await self.gate.wait()
        return TurnOutcome(usage=Usage(0, 0, 0), explicit_reply=False)


async def _sink(event) -> None:
    pass


def _request(i: int) -> TurnRequest:
    if i % 4 == 3:
        origin = Origin.CRON if i % 8 == 3 else Origin.SUBAGENT
    else:
        origin = Origin.USER
    cid = "hot" if i % 4 == 0 else f"distinct-{i}"
    return TurnRequest(
        origin=origin,
        source=Source(channel="demo", chat_id=cid, sender_id="demo", chat_type=ChatType.DM),
        text="held request",
        conversation=cid,
    )


async def exercise(requests: int, *, bounded: bool) -> dict:
    options = {}
    rejected_error: tuple[type[Exception], ...] = ()
    if bounded:
        from rincode.spine.admission import AdmissionLimits, SchedulerOverloadedError

        options["limits"] = AdmissionLimits()
        rejected_error = (SchedulerOverloadedError,)

    runner = _HeldRunner()
    scheduler = Scheduler(runner, OriginPools(user=4, system=2), _sink, **options)
    accepted, rejected = Counter(), Counter()
    gc.collect()
    tracemalloc.start(1)
    try:
        for i in range(requests):
            req = _request(i)
            try:
                scheduler.submit(req)
            except rejected_error as error:
                rejected[error.scope] += 1
            else:
                accepted["user" if req.origin is Origin.USER else "system"] += 1
        retained_bytes, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    try:
        lanes = len(scheduler._lanes)
        for _ in range(5):
            await asyncio.sleep(0)
        if runner.started != {"user": 4, "system": 2}:
            raise RuntimeError("runner did not occupy the expected slots")
        if accepted.total() + rejected.total() != requests:
            raise RuntimeError("unaccounted submissions")
        if bounded:
            policy = options["limits"]
            if accepted["user"] != policy.user or accepted["system"] != policy.system:
                raise RuntimeError("one admission pool starved or exceeded its limit")
            if not rejected["conversation"] or lanes > policy.system + policy.user:
                raise RuntimeError("hot conversation limit or lane admission failed")
    finally:
        await scheduler.shutdown(grace=0.0)
    report = {
        "mode": "bounded" if bounded else "unlimited",
        "submissions": requests,
        "accepted": dict(accepted),
        "rejected": dict(rejected),
        "active_runners": dict(runner.started),
        "lanes_at_burst": lanes,
        "traced_bytes_after_submit": retained_bytes,
        "traced_peak_bytes": peak_bytes,
    }
    if bounded:
        after = scheduler.admission_snapshot()
        if after["outstanding"] != {"user": 0, "system": 0} or after["lanes"] != 0:
            raise RuntimeError("admission or lane leak after shutdown")
        if after["accepted"] != dict(accepted) or after["rejected"] != dict(rejected):
            raise RuntimeError("scheduler counters disagree with the caller")
        report["after_shutdown"] = after
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=10000)
    parser.add_argument("--unlimited", action="store_true", help="Run the compatibility path with no admission ceiling")
    args = parser.parse_args()
    if not 1024 <= args.requests <= 20000:
        parser.error("choose between 1024 and 20000 requests")
    print(json.dumps(asyncio.run(exercise(args.requests, bounded=not args.unlimited)), sort_keys=True))


if __name__ == "__main__":
    main()
