"""Aggregate the latest unique proposals without serializing their sensitive fields."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from rincode.maintenance.journal import Journal


@dataclass
class _Group:
    states: Counter[str] = field(default_factory=Counter)
    failures: Counter[str] = field(default_factory=Counter)
    inconclusive: Counter[str] = field(default_factory=Counter)
    stages: Counter[str] = field(default_factory=Counter)
    known_calls: Counter[str] = field(default_factory=Counter)
    unknown_calls: Counter[str] = field(default_factory=Counter)
    durations: list[float] = field(default_factory=list)

    def add(self, item: dict[str, Any]) -> None:
        self.states[item["state"]] += 1
        if item["state"] == "inconclusive":
            self.inconclusive[item["reason"]] += 1
        elif item["state"] in {"failed", "interrupted"}:
            self.failures[item["reason"]] += 1
        reached = {event["state"] for event in item["events"]}
        for stage, state in (
            ("proposed", "pending"),
            ("verification_started", "verifying"),
            ("verified", "verified"),
            ("approved", "approved"),
        ):
            self.stages[stage] += int(state in reached)
        self.stages["exported"] += int(item["reason"] == "patch_exported")
        if item["checks"] or item.get("trials"):
            trials = item.get("trials") or [item["checks"]]
            phases = (trial[key] for trial in trials for key in ("baseline", "candidate"))
            self.durations.append(sum(p["duration_ms"] for p in phases if p["status"] != "not_run"))
        for name in ("provider_calls", "tool_calls"):
            if item.get(name) is None:
                self.unknown_calls[name] += 1
            else:
                self.known_calls[name] += item[name]

    def result(self) -> dict[str, Any]:
        times = sorted(self.durations)
        return {
            "requests": self.states.total(),
            "current_states": dict(self.states),
            "reached": dict(self.stages),
            "failure_reasons": dict(self.failures),
            "inconclusive_reasons": dict(self.inconclusive),
            "calls": {
                key: {"known_sum": self.known_calls[key], "unknown_requests": self.unknown_calls[key]}
                for key in ("provider_calls", "tool_calls")
            },
            "verification_command_ms": {
                "samples": len(times),
                "p95": round(times[(95 * len(times) - 1) // 100], 3) if times else None,
            },
        }


def summarize(journal: Journal, limit: int = 100) -> dict[str, Any]:
    """Latest admissions, including unsuccessful ones. No filtering on eventual outcome."""
    groups: dict[str, _Group] = {}
    for record in journal.recent(limit):
        groups.setdefault(record["source"], _Group()).add(record)
    return {
        "schema_version": "rincode.review-report.v1",
        "limit": limit,
        "requests": sum(group.states.total() for group in groups.values()),
        "by_source": {source: group.result() for source, group in sorted(groups.items())},
    }
