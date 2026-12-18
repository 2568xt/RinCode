"""Bound submitted turns independently of semaphore-protected runner slots.

All operations run on the Scheduler's event loop without suspension. Counters
cover the interval from acceptance until a handle's future is resolved, even
when an INJECT request is chained to an existing turn.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from typing import Literal

from rincode.spine.turn import Origin

Pool = Literal["user", "system"]


def pool_for(origin: Origin) -> Pool:
    if origin is Origin.USER:
        return "user"
    if origin is Origin.CRON or origin is Origin.SUBAGENT:
        return "system"
    raise ValueError(f"no pool mapping for origin {origin!r}")


@dataclass(frozen=True, slots=True)
class AdmissionLimits:
    user: int = 128
    system: int = 64
    conversation: int = 16

    def __post_init__(self) -> None:
        if any(type(n) is not int or n < 1 for n in (self.user, self.system, self.conversation)):
            raise ValueError("admission limits must be positive integers")


class SchedulerOverloadedError(Exception):
    """The request never entered a lane and has no handle or terminal event."""

    def __init__(self, scope: str):
        self.scope = scope
        super().__init__(f"scheduler {scope} admission limit reached")


class AdmissionController:
    def __init__(self, limits: AdmissionLimits):
        self._limits = limits
        self._by_conversation: Counter[str] = Counter()
        self._active = {"user": 0, "system": 0}
        self._peak = self._active.copy()
        self._accepted = self._active.copy()
        self._rejected = {**self._active, "conversation": 0}

    def acquire(self, origin: Origin, cid: str) -> None:
        pool = pool_for(origin)
        if self._by_conversation[cid] >= self._limits.conversation:
            self._rejected["conversation"] += 1
            raise SchedulerOverloadedError("conversation")
        if self._active[pool] >= getattr(self._limits, pool):
            self._rejected[pool] += 1
            raise SchedulerOverloadedError(pool)
        self._by_conversation[cid] += 1
        self._active[pool] += 1
        self._accepted[pool] += 1
        self._peak[pool] = max(self._peak[pool], self._active[pool])

    def release(self, origin: Origin, cid: str) -> None:
        self._active[pool_for(origin)] -= 1
        self._by_conversation[cid] -= 1
        if not self._by_conversation[cid]:
            del self._by_conversation[cid]

    def rollback(self, origin: Origin, cid: str) -> None:
        self.release(origin, cid)
        self._accepted[pool_for(origin)] -= 1

    def snapshot(self) -> dict:
        # Only bounded-cardinality aggregates. No message, user or conversation identifiers.
        return {
            "limits": asdict(self._limits),
            "outstanding": self._active.copy(),
            "peak_outstanding": self._peak.copy(),
            "accepted": self._accepted.copy(),
            "rejected": self._rejected.copy(),
        }
