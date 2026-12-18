from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from benchmarks.rincodebench.engineering_campaign import (
    ENGINEERING_PRICE_SNAPSHOT,
    EngineeringFixture,
    Limits,
    _config_identity,
    _replay_candidates,
    _tree_digest,
    accept_model_workspace,
    build_plan,
    cost_claim_eligibility,
    fixtures,
    offline_preflight,
    prepare_fixture,
    run_live,
    verify_evidence,
)
from rincode.config.schema import Config
from rincode.maintenance.acceptance import MaintenanceTask
from rincode.providers.base import LLMResponse


def test_reference_repair_passes_and_unrepaired_candidate_fails(tmp_path: Path) -> None:
    prepared = prepare_fixture(fixtures()[0], tmp_path)

    unrepaired = accept_model_workspace(prepared)
    assert unrepaired["accepted"] is False
    assert unrepaired["reason"] == "candidate_has_no_content_change"

    (prepared.model_workspace / "source.py").write_text(prepared.fixture.reference, encoding="utf-8")
    repaired = accept_model_workspace(prepared)
    assert repaired["accepted"] is True
    assert repaired["baseline"]["status"] == "failed"
    assert repaired["candidate_result"]["status"] == "passed"


def _fixture(task_id: str) -> EngineeringFixture:
    return next(fixture for fixture in fixtures() if fixture.task_id == task_id)


def _mutant_verdict(tmp_path: Path, task_id: str, source: str) -> dict[str, object]:
    prepared = prepare_fixture(_fixture(task_id), tmp_path)
    (prepared.model_workspace / "source.py").write_text(source, encoding="utf-8")
    return accept_model_workspace(prepared)


@pytest.mark.parametrize(
    ("task_id", "mutant"),
    [
        (
            "config-legacy-alias",
            _fixture("config-legacy-alias").reference.replace("value <= 0", "value < 0"),
        ),
        (
            "tool-argument-recovery",
            _fixture("tool-argument-recovery").reference.replace("not command.strip()", "not command"),
        ),
        (
            "session-history-roundtrip",
            """import json

def _valid(message):
    return isinstance(message, dict) and set(message) == {"role", "content"}

def dump_history(messages):
    if not isinstance(messages, list) or not all(_valid(message) for message in messages):
        raise ValueError("invalid message history")
    return json.dumps(list(reversed(messages)))

def load_history(raw):
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return []
    return value if isinstance(value, list) and all(_valid(message) for message in value) else []
""",
        ),
        (
            "async-task-cancellation",
            """import asyncio

class TaskOwner:
    def __init__(self):
        self.tasks = set()

    def add(self, task):
        self.tasks.add(task)

    @property
    def pending(self):
        return len(self.tasks)

    async def close(self):
        for task in self.tasks:
            task.cancel()
        self.tasks.clear()
""",
        ),
    ],
    ids=("nonpositive-timeout", "blank-command", "history-structure-order", "cancel-without-await"),
)
def test_visible_contract_mutants_are_rejected(tmp_path: Path, task_id: str, mutant: str) -> None:
    verdict = _mutant_verdict(tmp_path, task_id, mutant)

    assert verdict["accepted"] is False
    assert verdict["reason"] == "candidate_did_not_pass"


@pytest.mark.parametrize("fixture", fixtures(), ids=lambda fixture: fixture.task_id)
def test_every_reference_repair_passes_trusted_acceptance(tmp_path: Path, fixture: EngineeringFixture) -> None:
    prepared = prepare_fixture(fixture, tmp_path)
    (prepared.model_workspace / "source.py").write_text(fixture.reference, encoding="utf-8")

    verdict = accept_model_workspace(prepared)

    assert verdict["accepted"] is True


def test_protected_test_tampering_is_rejected(tmp_path: Path) -> None:
    prepared = prepare_fixture(fixtures()[1], tmp_path)
    (prepared.model_workspace / "test_public.py").write_text("# bypass\n", encoding="utf-8")

    report = accept_model_workspace(prepared)

    assert report["accepted"] is False
    assert report["reason"] == "candidate_changed_protected_path"


def test_scoring_tree_change_is_rejected_before_trusted_replay(tmp_path: Path) -> None:
    prepared = prepare_fixture(fixtures()[0], tmp_path)
    (prepared.scoring_workspace / "test_hidden.py").write_text("# compromised\n", encoding="utf-8")

    report = accept_model_workspace(prepared)

    assert report["accepted"] is False
    assert report["reason"] == "scoring_workspace_changed_before_acceptance"


def test_timeout_is_not_a_success(tmp_path: Path) -> None:
    fixture = EngineeringFixture(
        task_id="timeout",
        capability="timeout",
        prompt="",
        source="def check():\n    raise RuntimeError('broken')\n",
        reference="def check():\n    while True: pass\n",
        public_test="",
        hidden_test="",
    )
    prepared = prepare_fixture(fixture, tmp_path, timeout_seconds=0.05)
    task = MaintenanceTask(
        workspace=prepared.scoring_workspace,
        command=(sys.executable, "-c", "from source import check; check()"),
        allowed_paths=("source.py",),
        protected_paths=("test_public.py", "test_hidden.py", "verify_hidden.py"),
        timeout_seconds=0.05,
    )
    prepared.acceptance_task = task
    (prepared.model_workspace / "source.py").write_text(fixture.reference, encoding="utf-8")

    report = accept_model_workspace(prepared)

    assert report["accepted"] is False
    assert report["reason"] == "candidate_timeout"
    assert report["baseline"]["status"] == "failed"
    assert report["candidate_result"]["status"] == "timeout"


def test_incomplete_usage_cannot_support_cost_claim() -> None:
    eligible, reason = cost_claim_eligibility(
        [{"provider_dispatched": True, "input_tokens": 3, "output_tokens": None, "total_tokens": None}],
        price_evidence=True,
    )

    assert eligible is False
    assert reason == "usage_incomplete"


def test_offline_evidence_rejects_replay_tampering(tmp_path: Path) -> None:
    root = tmp_path / "evidence"
    report = offline_preflight(output_root=root, source_root=Path.cwd())
    assert report["passed"] is True
    assert verify_evidence(root)["verified"] is True

    (root / "offline.json").write_text("{}\n", encoding="utf-8")
    replay = verify_evidence(root)

    assert replay["verified"] is False
    assert "rewritten:offline.json" in replay["failures"]


def test_candidate_replay_reruns_trusted_acceptance_and_rejects_rewrite(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    prepared = prepare_fixture(fixtures()[0], tmp_path / "run")
    (prepared.model_workspace / "source.py").write_text(prepared.fixture.reference, encoding="utf-8")
    verdict = accept_model_workspace(prepared)
    candidate = evidence / "candidates" / prepared.fixture.task_id
    candidate.parent.mkdir()
    shutil.copytree(prepared.candidate_workspace, candidate)
    plan = build_plan(source_root=Path.cwd())
    (evidence / "trials.json").write_text(
        json.dumps(
            {
                "trials": [
                    {
                        "task_id": prepared.fixture.task_id,
                        "candidate_source": "candidates/" + prepared.fixture.task_id,
                        "candidate_tree_digest": _tree_digest(candidate),
                        "acceptance": {
                            "accepted": True,
                            "reason": verdict["reason"],
                            "changed_paths": verdict["changed_paths"],
                            "baseline": {
                                "status": verdict["baseline"]["status"],
                                "timed_out": verdict["baseline"]["timed_out"],
                            },
                            "candidate": {
                                "status": verdict["candidate_result"]["status"],
                                "timed_out": verdict["candidate_result"]["timed_out"],
                            },
                            "workspace_unchanged": verdict["workspace_unchanged"],
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    assert _replay_candidates(evidence, plan) == []
    (candidate / "source.py").write_text(prepared.fixture.source, encoding="utf-8")
    assert _replay_candidates(evidence, plan) == ["candidate_rewritten:config-legacy-alias"]


def test_engineering_peak_price_snapshot_bounds_the_frozen_pilot() -> None:
    plan = build_plan(source_root=Path.cwd(), runtime_config_override=_config_identity(_fake_live_config()))

    assert plan["pricing"] == ENGINEERING_PRICE_SNAPSHOT
    assert plan["budget"]["per_call_worst_case_cny"] == pytest.approx(0.2359296)
    assert plan["budget"]["worst_case_cny"] == pytest.approx(8.4934656)
    assert plan["budget"]["worst_case_cny"] <= plan["budget"]["hard_cap_cny"]


class _FakeLiveProvider:
    def get_default_model(self) -> str:
        return "deepseek/deepseek-v4-flash"

    async def chat(self, **_kwargs) -> LLMResponse:
        return LLMResponse(
            content="已检查。",
            finish_reason="stop",
            model="deepseek/DeepSeek-V4.1-Flash",
            usage={"prompt_tokens": 8, "completion_tokens": 3, "total_tokens": 11},
        )


def _fake_live_config(config_type: type[Config] = Config) -> Config:
    return config_type(
        agents={
            "defaults": {
                "workspace": ".",
                "model": "deepseek/deepseek-v4-flash",
                "provider": "deepseek",
                "max_tool_iterations": 2,
                "context_window_tokens": 65_536,
                "max_tokens": 8_192,
            }
        }
    )


@pytest.mark.asyncio
async def test_live_bootstraps_new_budget_ledger_and_seals_replayable_evidence(tmp_path: Path) -> None:
    source_root = tmp_path / "runtime-checkout"
    shutil.copytree(Path.cwd() / "rincode", source_root / "rincode", ignore=shutil.ignore_patterns("__pycache__"))
    limits = Limits(hard_cap_cny=15)
    runtime_config = _config_identity(_fake_live_config())
    frozen = build_plan(source_root=source_root, limits=limits, runtime_config_override=runtime_config)
    plan_path = tmp_path / "frozen-plan.json"
    plan_path.write_text(json.dumps(frozen), encoding="utf-8")
    output = tmp_path / "live"

    report = await run_live(
        output_root=output,
        source_root=source_root,
        plan_path=plan_path,
        limits=limits,
        provider_factory=lambda _config: _FakeLiveProvider(),
        config_factory=_fake_live_config,
    )

    assert report["provider_calls_dispatched"] == 6
    assert (output / "provider-budget.jsonl").is_file()
    assert (output / "provider-budget.high-water.json").is_file()
    assert all(trial["served_models_observed"] == ["deepseek/DeepSeek-V4.1-Flash"] for trial in report["trials"])
    assert verify_evidence(output)["verified"] is True
