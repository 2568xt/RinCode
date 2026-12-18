"""Auditable, opt-in Coding Agent maintenance pilot for RinCodeBench.

``offline`` is fixture health only: it never calls a Provider and never reports
a model success rate. ``live`` is deliberately opt-in and stores enough raw
evidence to rebuild the verdict. The six fixtures are a pilot, not a claim of
statistical superiority.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Iterator, Sequence
from unittest.mock import patch

from benchmarks.rincodebench.canonical import canonical_digest
from benchmarks.rincodebench.fixtures.engineering import EngineeringFixture, fixtures

SCHEMA = "rincode.rincodebench.engineering-maintenance.v1"
DEFAULT_OUTPUT_ROOT = Path(".rincode/evidence/rincodebench-engineering")
_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_PROTECTED = ("test_public.py", "test_hidden.py", "verify_hidden.py")
_VOLATILE = {"__pycache__", ".pytest_cache", ".rincode"}
_LIVE_DISABLED_TOOLS = frozenset({"ask_user", "cron", "message", "spawn", "web_fetch", "web_search"})
ENGINEERING_PRICE_SNAPSHOT = {
    "snapshot_id": "deepseek-v4.1-flash-peak-2026-09-22",
    "requested_model": "deepseek/deepseek-v4-flash",
    "served_model": "deepseek/DeepSeek-V4.1-Flash",
    "cache_miss_usd_per_token": 0.30e-6,
    "cache_hit_usd_per_token": 0.006e-6,
    "output_usd_per_token": 1.20e-6,
    "source": "https://api-docs.deepseek.com/quick_start/pricing/",
    "rate_basis": "peak pricing; requested alias may be served by the retired-model successor",
}


class EngineeringCampaignError(RuntimeError):
    pass


def _suite_fixtures(suite: str) -> tuple[EngineeringFixture, ...]:
    if suite == "development":
        return fixtures()
    if suite == "holdout":
        from benchmarks.rincodebench.fixtures.engineering_holdout import fixtures as holdout_fixtures

        return holdout_fixtures()
    raise EngineeringCampaignError(f"unknown engineering suite: {suite}")


def _suite_file(suite: str) -> Path:
    names = {"development": "engineering.py", "holdout": "engineering_holdout.py"}
    if suite not in names:
        raise EngineeringCampaignError(f"unknown engineering suite: {suite}")
    return _REPOSITORY_ROOT / "benchmarks/rincodebench/fixtures" / names[suite]


@dataclass(frozen=True)
class Limits:
    max_tasks: int = 6
    max_provider_calls_per_task: int = 6
    max_provider_calls_total: int = 36
    turn_timeout_seconds: float = 120.0
    acceptance_timeout_seconds: float = 15.0
    hard_cap_cny: float = 30.0
    conservative_usd_to_cny: float = 8.0

    def validate(self, tasks: int, *, worst_case_cny: float | None) -> None:
        if tasks < 1 or tasks > self.max_tasks:
            raise EngineeringCampaignError("task count exceeds frozen pilot limit")
        if self.max_provider_calls_total < tasks or self.max_provider_calls_per_task < 1:
            raise EngineeringCampaignError("provider call limits are invalid")
        if self.hard_cap_cny <= 0 or self.conservative_usd_to_cny <= 0:
            raise EngineeringCampaignError("cost limits are invalid")
        if worst_case_cny is None:
            raise EngineeringCampaignError("no frozen local price snapshot exists for the configured model")
        if worst_case_cny > self.hard_cap_cny:
            raise EngineeringCampaignError("frozen worst-case Provider reserve exceeds --hard-cap-cny")


@dataclass
class PreparedFixture:
    fixture: EngineeringFixture
    root: Path
    model_workspace: Path
    scoring_workspace: Path
    candidate_workspace: Path
    initial_model: dict[str, str]
    initial_scoring: dict[str, str]
    acceptance_task: Any


def build_plan(
    *,
    source_root: Path,
    selected: Sequence[EngineeringFixture] | None = None,
    limits: Limits | None = None,
    runtime_config_override: dict[str, Any] | None = None,
    suite: str = "development",
) -> dict[str, Any]:
    """Freeze evaluator fixtures separately from the RinCode runtime checkout."""
    selected = tuple(selected or _suite_fixtures(suite))
    limits = limits or Limits()
    source_root = _validated_checkout(source_root)
    if len(selected) != 6 or len({item.task_id for item in selected}) != len(selected):
        raise EngineeringCampaignError("engineering suite must contain six unique frozen fixtures")
    runtime_config = (
        dict(runtime_config_override) if runtime_config_override is not None else _runtime_config_identity(source_root)
    )
    pricing = _frozen_pricing(runtime_config["model"])
    max_physical_calls = min(limits.max_provider_calls_total, len(selected) * limits.max_provider_calls_per_task)
    per_call_cny = (
        None
        if pricing is None
        else round(
            (
                runtime_config["context_window_tokens"] * pricing["cache_miss_usd_per_token"]
                + runtime_config["max_tokens"] * pricing["output_usd_per_token"]
            )
            * limits.conservative_usd_to_cny,
            8,
        )
    )
    evaluator_fixture = _suite_file(suite)
    evaluator_code = {
        "engineering_campaign.py": _file_hash(_REPOSITORY_ROOT / "benchmarks/rincodebench/engineering_campaign.py"),
        "maintenance_acceptance.py": _file_hash(_REPOSITORY_ROOT / "rincode/maintenance/acceptance.py"),
    }
    source_provenance = {}
    if suite == "holdout":
        from benchmarks.rincodebench.fixtures.engineering_holdout import SOURCE_PROVENANCE

        source_provenance = SOURCE_PROVENANCE
    plan = {
        "schema": SCHEMA + ".plan.v1",
        "kind": "exploratory_single_arm_pilot",
        "claim_limit": "No completion-rate comparison or statistical superiority claim is permitted.",
        "suite": suite,
        "suite_id": "engineering-maintenance-pilot-20260922-v3"
        if suite == "development"
        else "engineering-source-derived-holdout-20260922-v2",
        "tasks": [{"task_id": item.task_id, "capability": item.capability} for item in selected],
        "repetitions": 1,
        "evaluator_fixture_sha256": _file_hash(evaluator_fixture),
        "source_provenance": source_provenance,
        "evaluator_code_sha256": evaluator_code,
        "runtime_source": {
            "path": str(source_root),
            "git_commit": _git_commit(source_root),
            "tree_digest": _tree_digest(source_root),
        },
        "runtime_config": runtime_config,
        "effective_runtime": {
            "workspace_restricted": True,
            "state_isolated": True,
            "memory_backend": None,
            "plugin_tools": False,
            "mcp_servers": False,
            "disabled_tools": ["ask_user", "cron", "message", "spawn", "web_fetch", "web_search"],
        },
        "pricing": pricing,
        "budget": {
            "max_physical_provider_calls": max_physical_calls,
            "max_input_tokens_per_call": runtime_config["context_window_tokens"],
            "max_output_tokens_per_call": runtime_config["max_tokens"],
            "conservative_usd_to_cny": limits.conservative_usd_to_cny,
            "per_call_worst_case_cny": per_call_cny,
            "worst_case_cny": None if per_call_cny is None else round(max_physical_calls * per_call_cny, 8),
            "hard_cap_cny": limits.hard_cap_cny,
            "live_eligible": per_call_cny is not None and max_physical_calls * per_call_cny <= limits.hard_cap_cny,
        },
        "limits": asdict(limits),
        "live_opt_in": "--execute-live",
        "acceptance": {
            "baseline_must_fail": True,
            "candidate_must_pass": True,
            "allowed_paths": ["source.py"],
            "protected_paths": list(_PROTECTED),
        },
    }
    plan["plan_digest"] = _plan_digest(plan)
    return plan


def prepare_fixture(fixture: EngineeringFixture, root: Path, *, timeout_seconds: float = 15.0) -> PreparedFixture:
    """Create separated model/scoring workspaces; hidden grading never enters model tree."""
    from rincode.maintenance.acceptance import MaintenanceTask

    task_root = root / fixture.task_id
    model = task_root / "model"
    scoring = task_root / "scoring"
    candidate = task_root / "candidate"
    model.mkdir(parents=True)
    scoring.mkdir(parents=True)
    for workspace in (model, scoring):
        (workspace / "source.py").write_text(fixture.source, encoding="utf-8")
        (workspace / "test_public.py").write_text(fixture.public_test, encoding="utf-8")
    (scoring / "test_hidden.py").write_text(fixture.hidden_test, encoding="utf-8")
    (scoring / "verify_hidden.py").write_text(_hidden_verifier(), encoding="utf-8")
    task = MaintenanceTask(
        workspace=scoring,
        command=(sys.executable, "verify_hidden.py"),
        allowed_paths=("source.py",),
        protected_paths=_PROTECTED,
        timeout_seconds=timeout_seconds,
    )
    return PreparedFixture(fixture, task_root, model, scoring, candidate, _snapshot(model), _snapshot(scoring), task)


def offline_preflight(*, output_root: Path, source_root: Path, suite: str = "development") -> dict[str, Any]:
    """Validate baseline failure/reference success/tamper rejection without a model call."""
    output_root = Path(output_root).resolve()
    _ensure_new_output(output_root)
    plan = build_plan(source_root=source_root, suite=suite)
    _write_json(output_root / "plan.json", plan)
    checks: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="rincode-engineering-offline-") as temp:
        for fixture in _suite_fixtures(suite):
            prepared = prepare_fixture(fixture, Path(temp))
            baseline, reference_public, reference, tamper = _fixture_health(prepared)
            checks.append(
                {
                    "task_id": fixture.task_id,
                    "baseline": _acceptance_summary(baseline),
                    "reference_public": {
                        "status": reference_public["status"],
                        "timed_out": reference_public["timed_out"],
                    },
                    "reference": _acceptance_summary(reference),
                    "protected_tamper": _acceptance_summary(tamper),
                    "passed": baseline["baseline"]["status"] == "failed"
                    and reference_public["status"] == "passed"
                    and reference["accepted"] is True
                    and tamper["reason"] == "candidate_changed_protected_path",
                }
            )
    report = {
        "schema": SCHEMA + ".offline.v1",
        "plan_digest": plan["plan_digest"],
        "mode": "offline_fixture_health_only",
        "provider_calls": 0,
        "model_completion_rate": None,
        "claim": "No model was run; this is not a model completion result.",
        "checks": checks,
        "passed": all(item["passed"] for item in checks),
    }
    _write_json(output_root / "offline.json", report)
    _seal(output_root, ("plan.json", "offline.json"))
    return report


def accept_model_workspace(prepared: PreparedFixture) -> dict[str, Any]:
    """Rebuild trusted scoring inputs, then overlay only model-tree deltas."""
    from rincode.maintenance.acceptance import accept_maintenance_task

    if _snapshot(prepared.scoring_workspace) != prepared.initial_scoring:
        return {
            "accepted": False,
            "reason": "scoring_workspace_changed_before_acceptance",
            "workspace_unchanged": False,
            "baseline": {"status": "not_run"},
            "candidate_result": {"status": "not_run"},
        }
    if prepared.candidate_workspace.exists():
        shutil.rmtree(prepared.candidate_workspace)
    trusted_task = _trusted_task(prepared)
    shutil.copytree(trusted_task.workspace, prepared.candidate_workspace)
    _apply_model_delta(prepared)
    return accept_maintenance_task(trusted_task, prepared.candidate_workspace)


def cost_claim_eligibility(call_records: Sequence[dict[str, Any]], *, price_evidence: bool = False) -> tuple[bool, str]:
    """Cost claims need complete physical-call usage and an independently frozen price source."""
    dispatched = [item for item in call_records if item.get("provider_dispatched")]
    if not dispatched or any(
        item.get(key) is None for item in dispatched for key in ("input_tokens", "output_tokens", "total_tokens")
    ):
        return False, "usage_incomplete"
    if not price_evidence:
        return False, "price_evidence_not_configured"
    return True, "eligible"


def verify_evidence(output_root: Path) -> dict[str, Any]:
    output_root = Path(output_root).resolve()
    manifest_path = output_root / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"verified": False, "reason": f"manifest_unreadable:{type(exc).__name__}"}
    failures: list[str] = []
    source_current_match: bool | None = None
    for relative, expected in manifest.get("files", {}).items():
        path = output_root / relative
        if not path.is_file():
            failures.append(f"missing:{relative}")
        elif _file_hash(path) != expected:
            failures.append(f"rewritten:{relative}")
    plan_path = output_root / "plan.json"
    if plan_path.is_file():
        try:
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            if plan.get("plan_digest") != manifest.get("plan_digest"):
                failures.append("plan_digest_mismatch")
            elif plan.get("plan_digest") != _plan_digest(plan):
                failures.append("plan_digest_recompute_mismatch")
            fixture_path = _suite_file(plan.get("suite", "development"))
            if plan.get("evaluator_fixture_sha256") != _file_hash(fixture_path):
                failures.append("evaluator_fixture_changed")
            expected_evaluator = plan.get("evaluator_code_sha256")
            actual_evaluator = {
                "engineering_campaign.py": _file_hash(
                    _REPOSITORY_ROOT / "benchmarks/rincodebench/engineering_campaign.py"
                ),
                "maintenance_acceptance.py": _file_hash(_REPOSITORY_ROOT / "rincode/maintenance/acceptance.py"),
            }
            if expected_evaluator != actual_evaluator:
                failures.append("evaluator_code_changed_use_frozen_evaluator_version")
            try:
                source_root = _validated_checkout(Path(plan["runtime_source"]["path"]))
                source_current_match = _tree_digest(source_root) == plan["runtime_source"].get("tree_digest")
            except (KeyError, TypeError, EngineeringCampaignError):
                source_current_match = False
            failures.extend(_replay_candidates(output_root, plan))
        except json.JSONDecodeError:
            failures.append("plan_unreadable")
    else:
        failures.append("missing:plan.json")
    return {
        "verified": not failures,
        "reason": "ok" if not failures else "artifact_integrity_failed",
        "failures": failures,
        "source_current_match": source_current_match,
    }


async def run_live(
    *,
    output_root: Path,
    source_root: Path,
    plan_path: Path,
    limits: Limits,
    provider_factory: Any = None,
    config_factory: Any = None,
    suite: str = "development",
) -> dict[str, Any]:
    """Run actual RuntimeAssembly → AgentLoop → Provider, only after CLI opt-in.

    The Runtime modules are imported after switching ``sys.path`` to the chosen
    checkout, so an editable install from the evaluator checkout cannot become
    the accidental baseline runtime.
    """
    output_root = Path(output_root).resolve()
    _ensure_new_output(output_root)
    plan = _load_plan(plan_path)
    selected = _suite_fixtures(suite)
    current = build_plan(
        source_root=source_root,
        limits=limits,
        runtime_config_override=_config_identity(config_factory()) if config_factory is not None else None,
        suite=suite,
    )
    if plan.get("plan_digest") != current.get("plan_digest"):
        raise EngineeringCampaignError("frozen plan does not match selected source checkout or limits")
    limits.validate(len(selected), worst_case_cny=plan.get("budget", {}).get("worst_case_cny"))
    if plan.get("budget", {}).get("live_eligible") is not True:
        raise EngineeringCampaignError("frozen plan has no eligible price-backed budget")
    _write_json(output_root / "plan.json", plan)
    started = time.perf_counter()
    trials: list[dict[str, Any]] = []
    with _runtime_from_checkout(Path(source_root)):
        from benchmarks.rincodebench.budget import (
            BudgetGuardedProvider,
            ProviderBudgetConfig,
            ProviderBudgetLedger,
            provider_call_budget_scope,
        )
        from benchmarks.rincodebench.host import RecordingOutlet, RuntimeTrialHost
        from benchmarks.rincodebench.usage import RecordingProvider, UsageRecorder, usage_scope
        from rincode.cli._helpers import make_provider
        from rincode.config.loader import load_config
        from rincode.config.paths import RuntimePaths
        from rincode.config.rincode import RinCodeConfig
        from rincode.config.schema import Config as RuntimeConfig
        from rincode.spine import ChatType, Origin, Source, TurnRequest

        config = _make_runtime_config(config_factory, RuntimeConfig) if config_factory is not None else load_config()
        actual_config = _config_identity(config)
        if actual_config != plan["runtime_config"]:
            raise EngineeringCampaignError("runtime model/config drifted after plan freeze")
        config.tools.restrict_to_workspace = True
        config.tools.mcp_servers = {}
        config.tools.disabled_tools = sorted(set(config.tools.disabled_tools) | _LIVE_DISABLED_TOOLS)
        rincode_config = RinCodeConfig(
            base=config, memory={"backend": None}, plugins={"disabled": []}, skill_forge={"router": {"enabled": False}}
        )
        provider = provider_factory(config) if provider_factory is not None else make_provider(config)
        recorder = UsageRecorder()
        pricing = plan["pricing"]
        budget_config = ProviderBudgetConfig(
            hard_cap_cny=limits.hard_cap_cny,
            external_service_reserve_cny=0.0,
            max_total_request_attempts=limits.max_provider_calls_total,
            max_additional_request_attempts=limits.max_provider_calls_total,
            max_input_tokens_per_call=int(plan["budget"]["max_input_tokens_per_call"]),
            max_output_tokens_per_call=int(plan["budget"]["max_output_tokens_per_call"]),
            input_cache_miss_usd_per_million=float(pricing["cache_miss_usd_per_token"]) * 1_000_000,
            output_usd_per_million=float(pricing["output_usd_per_token"]) * 1_000_000,
            conservative_usd_to_cny_multiplier=limits.conservative_usd_to_cny,
            approval_digest=plan["plan_digest"],
        )
        # A fresh ledger must atomically create its high-water file before it
        # can carry the frozen approval digest. Existing ledgers are never
        # bootstrapped under approval, preventing a missing record from being
        # silently treated as approved history.
        budget_path = output_root / "provider-budget.jsonl"
        bootstrap_ledger = ProviderBudgetLedger(budget_path, replace(budget_config, approval_digest=None))
        bootstrap_ledger.snapshot()
        budget_ledger = ProviderBudgetLedger(budget_path, budget_config)
        tracked = RecordingProvider(BudgetGuardedProvider(provider, ledger=budget_ledger), recorder=recorder)
        # The reserve is checked before dispatch. Actual cost is intentionally
        # not claimed unless a caller supplies a separate price-evidence layer.
        dispatched = 0
        for fixture in selected:
            if dispatched + limits.max_provider_calls_per_task > limits.max_provider_calls_total:
                trials.append({"task_id": fixture.task_id, "status": "budget_exhausted", "acceptance": None})
                continue
            with tempfile.TemporaryDirectory(prefix="rincode-engineering-live-") as temp:
                prepared = prepare_fixture(fixture, Path(temp), timeout_seconds=limits.acceptance_timeout_seconds)
                config.agents.defaults.workspace = str(prepared.model_workspace)
                outlet = RecordingOutlet("rincodebench-engineering")
                paths = RuntimePaths(workspace=prepared.model_workspace, state=prepared.root / "runtime-state")
                with patch("rincode.cli._plugin_stack.build_plugin_tools", return_value=[]):
                    host = await RuntimeTrialHost.build(
                        config=config,
                        rincode_config=rincode_config,
                        provider=tracked,
                        cron_service=None,
                        outlet=outlet,
                        paths=paths,
                    )
                before_calls = len(recorder.records())
                trial_started = time.perf_counter()
                try:
                    request = TurnRequest(
                        origin=Origin.USER,
                        source=Source(
                            channel="rincodebench-engineering",
                            chat_id=fixture.task_id,
                            sender_id="benchmark",
                            chat_type=ChatType.DM,
                        ),
                        conversation=f"engineering:{fixture.task_id}",
                        text=fixture.prompt,
                    )
                    with (
                        usage_scope(call_role="main_agent"),
                        provider_call_budget_scope(
                            trial_id=fixture.task_id,
                            max_logical_calls=limits.max_provider_calls_per_task,
                            max_attempts_per_call=1,
                            max_input_tokens_per_call=int(plan["budget"]["max_input_tokens_per_call"]),
                            max_output_tokens_per_call=int(plan["budget"]["max_output_tokens_per_call"]),
                        ),
                    ):
                        observation = await asyncio.wait_for(host.run(request), timeout=limits.turn_timeout_seconds)
                    outcome_status = getattr(getattr(observation, "outcome", None), "status", None)
                    outcome_status = getattr(outcome_status, "value", outcome_status)
                    if observation.failure_category == "task_budget_exhausted" or outcome_status == "exhausted":
                        status = "budget_exhausted"
                    elif observation.runtime_state.value.startswith("completed"):
                        status = "completed"
                    else:
                        status = observation.runtime_state.value
                except asyncio.TimeoutError:
                    observation, status = None, "timeout"
                except Exception as exc:  # evidence needs an infra/provider distinction, not a fabricated pass
                    observation, status = None, f"infrastructure_failure:{type(exc).__name__}"
                finally:
                    await host.close()
                acceptance = accept_model_workspace(prepared)
                call_records = [asdict(item) for item in recorder.records()[before_calls:]]
                dispatched = budget_ledger.snapshot().request_attempts
                cost_eligible, cost_reason = cost_claim_eligibility(call_records, price_evidence=True)
                usage_complete = cost_reason != "usage_incomplete"
                trial = {
                    "task_id": fixture.task_id,
                    "status": status,
                    "latency_ms": round((time.perf_counter() - trial_started) * 1000, 3),
                    "runtime_state": getattr(getattr(observation, "runtime_state", None), "value", None),
                    "failure_category": getattr(observation, "failure_category", None),
                    "provider_calls": call_records,
                    "served_models_observed": sorted(
                        {
                            str(item["model"])
                            for item in call_records
                            if item.get("provider_dispatched") and item.get("model")
                        }
                    ),
                    "physical_provider_ledger": asdict(budget_ledger.snapshot()),
                    "usage_complete": usage_complete,
                    "cost_claim_eligible": cost_eligible,
                    "cost_claim_reason": cost_reason,
                    "estimated_cost_cny": _actual_cost_cny(
                        call_records, plan["pricing"], limits.conservative_usd_to_cny
                    )
                    if cost_eligible
                    else None,
                    "model_tree_before": prepared.initial_model,
                    "model_tree_after": _snapshot(prepared.model_workspace),
                    "acceptance": _acceptance_summary(acceptance),
                }
                artifact = output_root / "candidates" / fixture.task_id
                artifact.parent.mkdir(exist_ok=True)
                shutil.copytree(prepared.candidate_workspace, artifact)
                trial["candidate_source"] = artifact.relative_to(output_root).as_posix()
                trial["candidate_tree_digest"] = _tree_digest(artifact)
                trials.append(trial)
                if not usage_complete and call_records:
                    trials.append({"status": "stopped_usage_incomplete", "reason": "future paid calls stopped"})
                    break
    report = {
        "schema": SCHEMA + ".live.v1",
        "plan_digest": plan["plan_digest"],
        "mode": "live",
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        "trials": trials,
        "provider_calls_dispatched": dispatched,
        "result_complete": len([t for t in trials if "task_id" in t]) == len(selected),
        "statistical_claim": "exploratory single-arm pilot only",
    }
    _write_json(output_root / "trials.json", report)
    _seal(
        output_root,
        tuple(
            name
            for name in ("plan.json", "trials.json", "provider-budget.jsonl", "provider-budget.high-water.json")
            if (output_root / name).is_file()
        ),
    )
    return report


def _fixture_health(prepared: PreparedFixture) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    from rincode.maintenance.acceptance import _run_command, accept_maintenance_task

    task = _trusted_task(prepared)
    baseline = _run_command(task.workspace, task.command, task.timeout_seconds)
    reference = prepared.root / "reference"
    shutil.copytree(task.workspace, reference)
    (reference / "source.py").write_text(prepared.fixture.reference, encoding="utf-8")
    reference_public = _run_command(
        reference, (sys.executable, "test_public.py"), prepared.acceptance_task.timeout_seconds
    )
    accepted_reference = accept_maintenance_task(task, reference)
    tamper = prepared.root / "tamper"
    shutil.copytree(task.workspace, tamper)
    (tamper / "test_public.py").write_text("# tampered\n", encoding="utf-8")
    rejected_tamper = accept_maintenance_task(task, tamper)
    return ({"baseline": baseline}, reference_public, accepted_reference, rejected_tamper)


def _apply_model_delta(prepared: PreparedFixture) -> None:
    after = _snapshot(prepared.model_workspace)
    for relative in sorted(set(prepared.initial_model) | set(after)):
        destination = prepared.candidate_workspace / relative
        if relative not in after:
            destination.unlink(missing_ok=True)
        elif prepared.initial_model.get(relative) != after[relative]:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(prepared.model_workspace / relative, destination)


def _trusted_task(prepared: PreparedFixture) -> Any:
    """Materialize scorer-owned bytes anew so sibling-tree writes cannot alter grade inputs."""
    from rincode.maintenance.acceptance import MaintenanceTask

    root = prepared.root / "trusted-scoring"
    if root.exists():
        shutil.rmtree(root)
    root.mkdir()
    (root / "source.py").write_text(prepared.fixture.source, encoding="utf-8")
    (root / "test_public.py").write_text(prepared.fixture.public_test, encoding="utf-8")
    (root / "test_hidden.py").write_text(prepared.fixture.hidden_test, encoding="utf-8")
    (root / "verify_hidden.py").write_text(_hidden_verifier(), encoding="utf-8")
    return MaintenanceTask(
        workspace=root,
        command=prepared.acceptance_task.command,
        allowed_paths=("source.py",),
        protected_paths=_PROTECTED,
        timeout_seconds=prepared.acceptance_task.timeout_seconds,
    )


def _snapshot(root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if any(part in _VOLATILE for part in path.relative_to(root).parts) or path.is_symlink() or not path.is_file():
            continue
        result[path.relative_to(root).as_posix()] = _file_hash(path)
    return result


def _hidden_verifier() -> str:
    return """import subprocess, sys\n\ndef main():\n    public = subprocess.run([sys.executable, "test_public.py"], timeout=10)\n    if public.returncode != 0:\n        return public.returncode\n    hidden = subprocess.run([sys.executable, "-m", "pytest", "-q", "test_hidden.py"], timeout=10)\n    return hidden.returncode\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n"""


def _acceptance_summary(value: dict[str, Any]) -> dict[str, Any]:
    baseline = value.get("baseline", {})
    candidate = value.get("candidate_result", {})
    return {
        "accepted": value.get("accepted") is True,
        "reason": value.get("reason"),
        "changed_paths": value.get("changed_paths", []),
        "baseline": {"status": baseline.get("status"), "timed_out": baseline.get("timed_out")},
        "candidate": {"status": candidate.get("status"), "timed_out": candidate.get("timed_out")},
        "workspace_unchanged": value.get("workspace_unchanged"),
    }


def _ensure_new_output(path: Path) -> None:
    if path.exists():
        raise EngineeringCampaignError(f"output root already exists: {path}")
    path.mkdir(parents=True)


def _seal(root: Path, files: Sequence[str]) -> None:
    plan = json.loads((root / "plan.json").read_text(encoding="utf-8"))
    _write_json(
        root / "manifest.json",
        {
            "schema": SCHEMA + ".manifest.v1",
            "plan_digest": plan["plan_digest"],
            "files": {name: _file_hash(root / name) for name in files},
        },
    )


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _load_plan(path: Path) -> dict[str, Any]:
    try:
        plan = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EngineeringCampaignError(f"plan unreadable: {exc}") from exc
    if plan.get("schema") != SCHEMA + ".plan.v1" or not isinstance(plan.get("plan_digest"), str):
        raise EngineeringCampaignError("plan schema is invalid")
    return plan


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_digest(root: Path) -> str:
    # Runtime identity is the checkout tree, excluding VCS and transient files.
    ignored = {".git", ".worktrees", ".venv", "node_modules"}
    payload = [
        (path.relative_to(root).as_posix(), _file_hash(path))
        for path in sorted(root.rglob("*"))
        if path.is_file() and not any(part in ignored | _VOLATILE for part in path.relative_to(root).parts)
    ]
    return canonical_digest(payload)


def _plan_digest(plan: dict[str, Any]) -> str:
    stable = {key: value for key, value in plan.items() if key not in {"plan_digest", "runtime_source"}}
    runtime = plan.get("runtime_source", {})
    stable["runtime_source"] = {"git_commit": runtime.get("git_commit"), "tree_digest": runtime.get("tree_digest")}
    return canonical_digest(stable)


def _validated_checkout(path: Path) -> Path:
    root = Path(path).expanduser().resolve()
    if not root.is_dir() or Path(path).expanduser().is_symlink():
        raise EngineeringCampaignError(f"source root is not a real directory: {path}")
    if not (root / "rincode").is_dir():
        raise EngineeringCampaignError(f"source root has no RinCode package: {root}")
    # A repository may contain managed worktrees or virtualenv links. Only the
    # imported runtime package must be link-free for provenance isolation.
    if any(item.is_symlink() for item in (root / "rincode").rglob("*")):
        raise EngineeringCampaignError(
            "RinCode runtime package contains symlinks; isolated provenance cannot be established"
        )
    return root


def _replay_candidates(output_root: Path, plan: dict[str, Any]) -> list[str]:
    trials_path = output_root / "trials.json"
    if not trials_path.is_file():
        return []
    try:
        trials = json.loads(trials_path.read_text(encoding="utf-8")).get("trials", [])
    except (OSError, json.JSONDecodeError):
        return ["trials_unreadable"]
    known = {fixture.task_id: fixture for fixture in _suite_fixtures(plan.get("suite", "development"))}
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="rincode-engineering-replay-") as temp:
        for trial in trials:
            task_id = trial.get("task_id")
            if task_id is None:
                continue
            fixture = known.get(task_id)
            candidate_name = trial.get("candidate_source")
            if fixture is None or not isinstance(candidate_name, str):
                failures.append(f"candidate_metadata_invalid:{task_id}")
                continue
            candidate = (output_root / candidate_name).resolve()
            if not _is_within(candidate, output_root) or not candidate.is_dir():
                failures.append(f"candidate_missing:{task_id}")
                continue
            if _tree_digest(candidate) != trial.get("candidate_tree_digest"):
                failures.append(f"candidate_rewritten:{task_id}")
                continue
            prepared = prepare_fixture(fixture, Path(temp) / task_id)
            from rincode.maintenance.acceptance import accept_maintenance_task

            replay = _acceptance_summary(accept_maintenance_task(_trusted_task(prepared), candidate))
            if replay != trial.get("acceptance"):
                failures.append(f"candidate_acceptance_mismatch:{task_id}")
    return failures


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _runtime_config_identity(source_root: Path) -> dict[str, Any]:
    """Freeze only non-secret runtime fields that bound a live request."""
    with _runtime_from_checkout(source_root):
        from rincode.config.loader import load_config

        config = load_config()
        return _config_identity(config)


def _config_identity(config: Any) -> dict[str, Any]:
    defaults = config.agents.defaults
    model = str(defaults.model)
    return {
        "model": model,
        "provider": config.get_provider_name(model),
        "context_window_tokens": int(defaults.context_window_tokens),
        "max_tokens": int(defaults.max_tokens),
        "max_tool_iterations": int(defaults.max_tool_iterations),
        "temperature": float(defaults.temperature),
        "reasoning_effort": defaults.reasoning_effort,
        "effective_disabled_tools": sorted(set(config.tools.disabled_tools) | _LIVE_DISABLED_TOOLS),
        "tool_search": _public_config_value(config.tools.tool_search),
    }


def _make_runtime_config(factory: Any, config_type: Any) -> Any:
    """Tests may request the selected checkout's Config class explicitly."""
    try:
        return factory(config_type)
    except TypeError:
        return factory()


def _public_config_value(value: Any) -> Any:
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump(mode="json")
    if isinstance(value, dict):
        return dict(value)
    return str(value)


def _frozen_pricing(model: str) -> dict[str, Any] | None:
    """Use the engineering peak-price snapshot; do not fetch a live catalog."""
    if model != ENGINEERING_PRICE_SNAPSHOT["requested_model"]:
        return None
    return dict(ENGINEERING_PRICE_SNAPSHOT)


def _actual_cost_cny(records: Sequence[dict[str, Any]], pricing: dict[str, Any], usd_to_cny: float) -> float:
    total_usd = sum(
        int(item["input_tokens"]) * float(pricing["cache_miss_usd_per_token"])
        + int(item["output_tokens"]) * float(pricing["output_usd_per_token"])
        for item in records
        if item.get("provider_dispatched")
    )
    return round(total_usd * usd_to_cny, 8)


def _git_commit(root: Path) -> str | None:
    git = shutil.which("git")
    if git is None:
        raise EngineeringCampaignError("git is required to freeze runtime identity")
    completed = subprocess.run([git, "rev-parse", "HEAD"], cwd=root, text=True, capture_output=True, check=False)
    return completed.stdout.strip() if completed.returncode == 0 else None


@contextlib.contextmanager
def _runtime_from_checkout(source_root: Path) -> Iterator[None]:
    """Make a fresh CLI process import production runtime from ``source_root``."""
    source_root = _validated_checkout(source_root)
    old_path = list(sys.path)
    bound = {"benchmarks.rincodebench.host", "benchmarks.rincodebench.usage", "benchmarks.rincodebench.budget"}

    def runtime_bound(name: str) -> bool:
        return name == "rincode" or name.startswith("rincode.") or name in bound

    previous = {name: module for name, module in list(sys.modules.items()) if runtime_bound(name)}
    for name in previous:
        sys.modules.pop(name, None)
    sys.path.insert(0, str(source_root))
    try:
        import rincode

        if not Path(rincode.__file__).resolve().is_relative_to(source_root):
            raise EngineeringCampaignError("runtime import escaped the frozen source checkout")
        yield
    finally:
        for name in [item for item in sys.modules if runtime_bound(item)]:
            sys.modules.pop(name, None)
        sys.modules.update(previous)
        sys.path[:] = old_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("plan", "offline", "live", "verify"), default="plan")
    parser.add_argument("--suite", choices=("development", "holdout"), default="development")
    parser.add_argument(
        "--source-root", type=Path, default=None, help="RinCode runtime checkout; required except verify"
    )
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--plan", type=Path, help="frozen plan required by live mode")
    parser.add_argument("--execute-live", action="store_true", help="explicitly allow Provider calls")
    parser.add_argument("--max-provider-calls-per-task", type=int, default=6)
    parser.add_argument("--max-provider-calls-total", type=int, default=36)
    parser.add_argument(
        "--hard-cap-cny", type=float, default=30.0, help="hard cap checked against frozen price snapshot"
    )
    args = parser.parse_args(argv)
    try:
        if args.mode != "verify" and args.source_root is None:
            raise EngineeringCampaignError("--source-root is required for plan, offline, and live modes")
        limits = Limits(
            max_provider_calls_per_task=args.max_provider_calls_per_task,
            max_provider_calls_total=args.max_provider_calls_total,
            hard_cap_cny=args.hard_cap_cny,
        )
        if args.mode == "plan":
            plan = build_plan(source_root=args.source_root, limits=limits, suite=args.suite)
            _ensure_new_output(args.output_root.resolve())
            _write_json(args.output_root.resolve() / "plan.json", plan)
            print(json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True))
            return 0
        if args.mode == "offline":
            print(
                json.dumps(
                    offline_preflight(output_root=args.output_root, source_root=args.source_root, suite=args.suite),
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
            )
            return 0
        if args.mode == "verify":
            result = verify_evidence(args.output_root)
            print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
            return 0 if result["verified"] else 1
        if not args.execute_live:
            raise EngineeringCampaignError("live mode requires --execute-live; default mode never calls a Provider")
        if args.plan is None:
            raise EngineeringCampaignError("live mode requires --plan from a prior plan invocation")
        print(
            json.dumps(
                asyncio.run(
                    run_live(
                        output_root=args.output_root,
                        source_root=args.source_root,
                        plan_path=args.plan,
                        limits=limits,
                        suite=args.suite,
                    )
                ),
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        )
        return 0
    except EngineeringCampaignError as exc:
        parser.exit(2, f"engineering campaign aborted: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
