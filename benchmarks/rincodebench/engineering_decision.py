"""Fail-closed retention decision for engineering-campaign holdouts.

This module accepts already parsed ``engineering_campaign`` ``trials.json``
payloads.  It deliberately performs no file I/O and makes no model call: the
same inputs always yield the same decision record.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

_REPEATS = 3
_TASK_COUNT = 6
_EPSILON = 1e-12


def decide_engineering_holdout(
    baseline_runs: Sequence[Mapping[str, Any]],
    candidate_runs: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Return a pre-registered ``retain`` or ``rollback`` decision.

    A run is one parsed ``trials.json`` report.  The decision is intentionally
    bounded to three paired repeats of the same six task ids; malformed,
    incomplete, usage-unknown, or price-unknown inputs fail closed to rollback.
    It reports descriptive counts only and does not extrapolate this small
    holdout to a population-level quality claim.
    """
    validation, baseline = _validate_arm("baseline", baseline_runs)
    candidate_validation, candidate = _validate_arm("candidate", candidate_runs)
    validation.extend(candidate_validation)
    if baseline is not None and candidate is not None and baseline["task_ids"] != candidate["task_ids"]:
        validation.append("task_id_sets_differ")

    if validation or baseline is None or candidate is None:
        return _rollback(
            ["preregistration_incomplete", *validation],
            validation=sorted(set(validation)),
        )

    baseline_metrics = _aggregate_arm(baseline["runs"], baseline["task_ids"])
    candidate_metrics = _aggregate_arm(candidate["runs"], candidate["task_ids"])
    baseline_delivery = baseline_metrics["totals"]["verified_delivery"]
    candidate_delivery = candidate_metrics["totals"]["verified_delivery"]
    per_task = _per_task_differences(baseline_metrics, candidate_metrics)

    common_failures = []
    if baseline_delivery < 1:
        common_failures.append("baseline_has_no_verified_delivery")
    degraded = [row["task_id"] for row in per_task if row["verified_delivery_delta"] < 0]
    if degraded:
        common_failures.append("verified_delivery_regressed:" + ",".join(degraded))

    baseline_call_per_delivery = _per_delivery(baseline_metrics["totals"]["provider_calls"], baseline_delivery)
    candidate_call_per_delivery = _per_delivery(candidate_metrics["totals"]["provider_calls"], candidate_delivery)
    baseline_cost_per_delivery = _per_delivery(baseline_metrics["totals"]["cost_cny"], baseline_delivery)
    candidate_cost_per_delivery = _per_delivery(candidate_metrics["totals"]["cost_cny"], candidate_delivery)
    improved_tasks = sum(row["verified_delivery_delta"] > 0 for row in per_task)
    cheaper_call_tasks = sum(row["provider_calls_delta"] < 0 for row in per_task)
    artifact_nonregression = (
        candidate_metrics["totals"]["artifact_pass"] >= baseline_metrics["totals"]["artifact_pass"]
    )

    delivery_growth = (
        candidate_delivery >= baseline_delivery + 2
        and improved_tasks >= 2
        and _not_greater(candidate_call_per_delivery, baseline_call_per_delivery)
        and _not_greater(candidate_cost_per_delivery, baseline_cost_per_delivery)
    )
    equal_delivery_efficiency = (
        baseline_delivery >= 1
        and candidate_delivery == baseline_delivery
        and artifact_nonregression
        and candidate_call_per_delivery <= baseline_call_per_delivery * 0.85 + _EPSILON
        and _not_greater(candidate_cost_per_delivery, baseline_cost_per_delivery)
        and cheaper_call_tasks >= 4
    )
    retain = not common_failures and (delivery_growth or equal_delivery_efficiency)
    reasons = list(common_failures)
    if not retain and not common_failures:
        reasons.append("neither_retention_gate_met")
    if retain:
        reasons.append("delivery_growth_gate" if delivery_growth else "equal_delivery_efficiency_gate")

    return {
        "schema": "rincode.rincodebench.engineering-decision.v1",
        "decision": "retain" if retain else "rollback",
        "retain": retain,
        "reason_codes": reasons,
        "preregistration": {
            "required_repeats_per_arm": _REPEATS,
            "required_tasks_per_run": _TASK_COUNT,
            "primary_metric": "verified_delivery = acceptance.accepted and status == completed",
            "population_claim": "not_supported_by_this_small_holdout",
        },
        "baseline": baseline_metrics,
        "candidate": candidate_metrics,
        "per_task_differences": per_task,
        "gates": {
            "baseline_has_verified_delivery": baseline_delivery >= 1,
            "no_task_verified_delivery_regression": not degraded,
            "delivery_growth": delivery_growth,
            "equal_delivery_efficiency": equal_delivery_efficiency,
            "improved_task_count": improved_tasks,
            "provider_call_reduction_task_count": cheaper_call_tasks,
            "artifact_nonregression": artifact_nonregression,
            "calls_per_verified_delivery": {
                "baseline": baseline_call_per_delivery,
                "candidate": candidate_call_per_delivery,
            },
            "cost_cny_per_verified_delivery": {
                "baseline": baseline_cost_per_delivery,
                "candidate": candidate_cost_per_delivery,
            },
        },
    }


def _validate_arm(
    label: str,
    runs: Sequence[Mapping[str, Any]],
) -> tuple[list[str], dict[str, Any] | None]:
    reasons: list[str] = []
    if len(runs) != _REPEATS:
        reasons.append(f"{label}_repeat_count_is_not_{_REPEATS}")
        return reasons, None
    normalized: list[list[Mapping[str, Any]]] = []
    expected_task_ids: set[str] | None = None
    for run_index, report in enumerate(runs):
        if not isinstance(report, Mapping):
            reasons.append(f"{label}_run_{run_index}_invalid")
            continue
        if report.get("result_complete") is not True:
            reasons.append(f"{label}_run_{run_index}_incomplete")
        trials = report.get("trials")
        if not isinstance(trials, list) or len(trials) != _TASK_COUNT:
            reasons.append(f"{label}_run_{run_index}_task_count_invalid")
            continue
        task_ids = [trial.get("task_id") for trial in trials if isinstance(trial, Mapping)]
        if len(task_ids) != _TASK_COUNT or any(not isinstance(task_id, str) or not task_id for task_id in task_ids):
            reasons.append(f"{label}_run_{run_index}_task_ids_invalid")
            continue
        if len(set(task_ids)) != _TASK_COUNT:
            reasons.append(f"{label}_run_{run_index}_task_ids_not_unique")
            continue
        task_id_set = set(task_ids)
        if expected_task_ids is None:
            expected_task_ids = task_id_set
        elif task_id_set != expected_task_ids:
            reasons.append(f"{label}_run_{run_index}_task_ids_differ")
        for trial in trials:
            _validate_trial(label, run_index, trial, reasons)
        normalized.append(list(trials))
    if reasons or expected_task_ids is None or len(normalized) != _REPEATS:
        return reasons, None
    return reasons, {"runs": normalized, "task_ids": tuple(sorted(expected_task_ids))}


def _validate_trial(label: str, run_index: int, trial: Mapping[str, Any], reasons: list[str]) -> None:
    task_id = trial.get("task_id", "<unknown>")
    prefix = f"{label}_run_{run_index}_task_{task_id}"
    if not isinstance(trial.get("runtime_state"), str) or not trial["runtime_state"]:
        reasons.append(prefix + "_runtime_missing")
    if not isinstance(trial.get("status"), str) or not trial["status"]:
        reasons.append(prefix + "_status_missing")
    acceptance = trial.get("acceptance")
    if not isinstance(acceptance, Mapping) or not isinstance(acceptance.get("accepted"), bool):
        reasons.append(prefix + "_acceptance_missing")
    if trial.get("usage_complete") is not True:
        reasons.append(prefix + "_usage_incomplete")
    if trial.get("cost_claim_eligible") is not True:
        reasons.append(prefix + "_price_not_eligible")
    cost = trial.get("estimated_cost_cny")
    if not _nonnegative_number(cost):
        reasons.append(prefix + "_cost_unknown")
    calls = trial.get("provider_calls")
    if not isinstance(calls, list):
        reasons.append(prefix + "_provider_calls_missing")
    elif not all(
        isinstance(call, Mapping) and isinstance(call.get("provider_dispatched"), bool) for call in calls
    ):
        reasons.append(prefix + "_provider_calls_invalid")


def _aggregate_arm(runs: Sequence[Sequence[Mapping[str, Any]]], task_ids: Sequence[str]) -> dict[str, Any]:
    per_task = {
        task_id: {"verified_delivery": 0, "artifact_pass": 0, "provider_calls": 0, "cost_cny": 0.0}
        for task_id in task_ids
    }
    for trials in runs:
        for trial in trials:
            row = per_task[trial["task_id"]]
            accepted = bool(isinstance(trial.get("acceptance"), Mapping) and trial["acceptance"].get("accepted") is True)
            row["artifact_pass"] += int(accepted)
            row["verified_delivery"] += int(accepted and trial.get("status") == "completed")
            row["provider_calls"] += sum(call.get("provider_dispatched") is True for call in trial["provider_calls"])
            row["cost_cny"] += float(trial["estimated_cost_cny"])
    rows = [{"task_id": task_id, **per_task[task_id]} for task_id in task_ids]
    totals = {
        key: sum(row[key] for row in rows)
        for key in ("verified_delivery", "artifact_pass", "provider_calls", "cost_cny")
    }
    return {"repeat_count": _REPEATS, "per_task": rows, "totals": totals}


def _per_task_differences(baseline: Mapping[str, Any], candidate: Mapping[str, Any]) -> list[dict[str, Any]]:
    baseline_rows = {row["task_id"]: row for row in baseline["per_task"]}
    candidate_rows = {row["task_id"]: row for row in candidate["per_task"]}
    return [
        {
            "task_id": task_id,
            "baseline": baseline_rows[task_id],
            "candidate": candidate_rows[task_id],
            "verified_delivery_delta": candidate_rows[task_id]["verified_delivery"]
            - baseline_rows[task_id]["verified_delivery"],
            "artifact_pass_delta": candidate_rows[task_id]["artifact_pass"] - baseline_rows[task_id]["artifact_pass"],
            "provider_calls_delta": candidate_rows[task_id]["provider_calls"] - baseline_rows[task_id]["provider_calls"],
            "cost_cny_delta": candidate_rows[task_id]["cost_cny"] - baseline_rows[task_id]["cost_cny"],
        }
        for task_id in sorted(baseline_rows)
    ]


def _rollback(reasons: list[str], *, validation: list[str]) -> dict[str, Any]:
    return {
        "schema": "rincode.rincodebench.engineering-decision.v1",
        "decision": "rollback",
        "retain": False,
        "reason_codes": reasons,
        "validation_failures": validation,
        "preregistration": {
            "required_repeats_per_arm": _REPEATS,
            "required_tasks_per_run": _TASK_COUNT,
            "primary_metric": "verified_delivery = acceptance.accepted and status == completed",
            "population_claim": "not_supported_by_this_small_holdout",
        },
    }


def _per_delivery(numerator: float | int, deliveries: int) -> float | None:
    return None if deliveries < 1 else numerator / deliveries


def _not_greater(candidate: float | None, baseline: float | None) -> bool:
    return candidate is not None and baseline is not None and candidate <= baseline + _EPSILON


def _nonnegative_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


__all__ = ["decide_engineering_holdout"]
