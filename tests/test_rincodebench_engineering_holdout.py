from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from benchmarks.rincodebench.engineering_campaign import _fixture_health, build_plan, prepare_fixture
from benchmarks.rincodebench.fixtures.engineering_holdout import BASELINE_COMMIT, SOURCE_PROVENANCE, fixtures
from rincode.maintenance.acceptance import _run_command


@pytest.mark.parametrize(
    ("fixture", "injected_defect_public_status"),
    [(fixture, "failed" if fixture.task_id == "holdout-cron-forward-warning" else "passed") for fixture in fixtures()],
    ids=lambda value: value.task_id if hasattr(value, "task_id") else value,
)
def test_holdout_fixture_health_and_injected_defect(
    tmp_path: Path, fixture, injected_defect_public_status: str
) -> None:
    prepared = prepare_fixture(fixture, tmp_path)

    baseline, reference_public, accepted_reference, tamper = _fixture_health(prepared)
    injected_defect_public = _run_command(
        prepared.model_workspace,
        (sys.executable, "test_public.py"),
        prepared.acceptance_task.timeout_seconds,
    )

    assert injected_defect_public["status"] == injected_defect_public_status
    assert baseline["baseline"]["status"] == "failed"
    assert reference_public["status"] == "passed"
    assert accepted_reference["accepted"] is True
    assert tamper["reason"] == "candidate_changed_protected_path"


def test_holdout_origin_metadata_is_frozen_and_complete() -> None:
    frozen_fixtures = fixtures()

    assert len(frozen_fixtures) == 6
    assert len({fixture.task_id for fixture in frozen_fixtures}) == 6
    for fixture in frozen_fixtures:
        provenance = SOURCE_PROVENANCE[fixture.task_id]
        assert provenance["commit"] == BASELINE_COMMIT
        assert provenance["path"].startswith("rincode/")
        assert provenance["function"]
        assert provenance["lines"]
        assert re.fullmatch(r"[0-9a-f]{64}", provenance["sha256"])
    assert "contract_adaptation" in SOURCE_PROVENANCE["holdout-history-timestamp-space"]
    assert "contract_completion" in SOURCE_PROVENANCE["holdout-cron-forward-warning"]


def test_cron_warning_contract_is_visible_and_public_matches_hidden() -> None:
    warning = "email: no recent session, skipped"
    cron = next(fixture for fixture in fixtures() if fixture.task_id == "holdout-cron-forward-warning")

    assert "<target_channel>: no recent session, skipped" in cron.prompt
    assert f'warnings == ["{warning}"]' in cron.public_test
    assert f'warnings == ["{warning}"]' in cron.hidden_test
    assert 'warnings.append(f"{target_channel}: no recent session, skipped")' in cron.reference


def test_holdout_plan_is_v2_while_development_suite_id_is_unchanged() -> None:
    runtime = {
        "model": "deepseek/deepseek-v4-flash",
        "provider": "deepseek",
        "context_window_tokens": 65_536,
        "max_tokens": 8_192,
        "max_tool_iterations": 40,
        "temperature": 0.1,
        "reasoning_effort": None,
        "effective_disabled_tools": [],
        "tool_search": {},
    }

    holdout = build_plan(source_root=Path.cwd(), suite="holdout", runtime_config_override=runtime)
    development = build_plan(source_root=Path.cwd(), suite="development", runtime_config_override=runtime)

    assert holdout["suite_id"] == "engineering-source-derived-holdout-20260922-v2"
    assert development["suite_id"] == "engineering-maintenance-pilot-20260922-v3"
