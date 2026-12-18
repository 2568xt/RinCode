from __future__ import annotations

from typing import Any

from benchmarks.rincodebench.engineering_decision import decide_engineering_holdout

TASK_IDS = tuple(f"task-{index}" for index in range(6))


def _runs(
    deliveries: dict[str, int],
    *,
    artifacts: dict[str, int] | None = None,
    calls: dict[str, int] | None = None,
    costs: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    artifacts = artifacts or deliveries
    calls = calls or {task_id: 10 for task_id in TASK_IDS}
    costs = costs or {task_id: 1.0 for task_id in TASK_IDS}
    reports = []
    for repeat in range(3):
        trials = []
        for task_id in TASK_IDS:
            accepted = repeat < artifacts[task_id]
            delivered = repeat < deliveries[task_id]
            trials.append(
                {
                    "task_id": task_id,
                    "runtime_state": "completed" if delivered else "provider_failed",
                    "status": "completed" if delivered else "budget_exhausted",
                    "acceptance": {"accepted": accepted},
                    "usage_complete": True,
                    "cost_claim_eligible": True,
                    "estimated_cost_cny": costs[task_id],
                    "provider_calls": [{"provider_dispatched": True} for _ in range(calls[task_id])],
                }
            )
        reports.append({"result_complete": True, "trials": trials})
    return reports


def _counts(*values: int) -> dict[str, int]:
    return dict(zip(TASK_IDS, values, strict=True))


def test_saving_money_while_losing_delivery_rolls_back() -> None:
    baseline = _runs(_counts(1, 1, 1, 0, 0, 0))
    candidate = _runs(_counts(1, 1, 0, 0, 0, 0), calls={task_id: 1 for task_id in TASK_IDS})

    result = decide_engineering_holdout(baseline, candidate)

    assert result["decision"] == "rollback"
    assert "verified_delivery_regressed:task-2" in result["reason_codes"]


def test_local_delivery_regression_rejects_an_otherwise_larger_total() -> None:
    baseline = _runs(_counts(2, 1, 1, 0, 0, 0))
    candidate = _runs(_counts(1, 2, 2, 1, 0, 0))

    result = decide_engineering_holdout(baseline, candidate)

    assert result["decision"] == "rollback"
    assert "verified_delivery_regressed:task-0" in result["reason_codes"]


def test_unknown_usage_or_missing_task_fails_closed() -> None:
    baseline = _runs(_counts(1, 1, 0, 0, 0, 0))
    candidate = _runs(_counts(2, 2, 0, 0, 0, 0))
    candidate[0]["trials"][0]["usage_complete"] = False

    result = decide_engineering_holdout(baseline, candidate)

    assert result["decision"] == "rollback"
    assert any("usage_incomplete" in reason for reason in result["validation_failures"])

    candidate = _runs(_counts(2, 2, 0, 0, 0, 0))
    candidate[2]["trials"].pop()
    result = decide_engineering_holdout(baseline, candidate)
    assert result["decision"] == "rollback"
    assert "candidate_run_2_task_count_invalid" in result["validation_failures"]


def test_delivery_growth_gate_retains() -> None:
    baseline = _runs(_counts(1, 1, 0, 0, 0, 0))
    candidate = _runs(_counts(2, 2, 0, 0, 0, 0))

    result = decide_engineering_holdout(baseline, candidate)

    assert result["decision"] == "retain"
    assert result["reason_codes"] == ["delivery_growth_gate"]


def test_equal_delivery_efficiency_gate_retains() -> None:
    deliveries = _counts(1, 1, 1, 1, 1, 1)
    baseline = _runs(deliveries)
    candidate = _runs(
        deliveries,
        calls=_counts(3, 3, 3, 3, 10, 10),
    )

    result = decide_engineering_holdout(baseline, candidate)

    assert result["decision"] == "retain"
    assert result["reason_codes"] == ["equal_delivery_efficiency_gate"]
    assert result["gates"]["provider_call_reduction_task_count"] == 4


def test_zero_baseline_verified_deliveries_rolls_back_without_ratio_error() -> None:
    no_deliveries = _counts(0, 0, 0, 0, 0, 0)

    result = decide_engineering_holdout(_runs(no_deliveries), _runs(no_deliveries))

    assert result["decision"] == "rollback"
    assert "baseline_has_no_verified_delivery" in result["reason_codes"]


def test_non_mapping_provider_call_fails_closed() -> None:
    baseline = _runs(_counts(1, 1, 0, 0, 0, 0))
    candidate = _runs(_counts(2, 2, 0, 0, 0, 0))
    candidate[0]["trials"][0]["provider_calls"] = ["not-a-call-record"]

    result = decide_engineering_holdout(baseline, candidate)

    assert result["decision"] == "rollback"
    assert any("provider_calls_invalid" in reason for reason in result["validation_failures"])


def test_missing_provider_dispatched_fails_closed() -> None:
    baseline = _runs(_counts(1, 1, 0, 0, 0, 0))
    candidate = _runs(_counts(2, 2, 0, 0, 0, 0))
    candidate[0]["trials"][0]["provider_calls"] = [{}]

    result = decide_engineering_holdout(baseline, candidate)

    assert result["decision"] == "rollback"
    assert any("provider_calls_invalid" in reason for reason in result["validation_failures"])


def test_non_mapping_run_fails_closed() -> None:
    baseline = _runs(_counts(1, 1, 0, 0, 0, 0))
    candidate: list[Any] = _runs(_counts(2, 2, 0, 0, 0, 0))
    candidate[0] = []

    result = decide_engineering_holdout(baseline, candidate)

    assert result["decision"] == "rollback"
    assert "candidate_run_0_invalid" in result["validation_failures"]
