from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from benchmarks.rincodebench.engineering_campaign import (
    _acceptance_summary,
    _replay_candidates,
    _tree_digest,
    accept_model_workspace,
    build_plan,
    prepare_fixture,
)
from benchmarks.rincodebench.fixtures.engineering_holdout import fixtures


def test_holdout_plan_binds_distinct_tasks_and_fixture_source() -> None:
    root = Path(__file__).resolve().parents[1]
    development = build_plan(source_root=root)
    holdout = build_plan(source_root=root, suite="holdout")

    assert development["runtime_config"] == holdout["runtime_config"]
    assert development["plan_digest"] != holdout["plan_digest"]
    assert {t["task_id"] for t in development["tasks"]}.isdisjoint(t["task_id"] for t in holdout["tasks"])
    expected = hashlib.sha256(
        (root / "benchmarks/rincodebench/fixtures/engineering_holdout.py").read_bytes()
    ).hexdigest()
    assert holdout["evaluator_fixture_sha256"] == expected
    assert holdout["source_provenance"]


def test_replay_uses_the_frozen_suite_and_rejects_relabeling(tmp_path: Path) -> None:
    prepared = prepare_fixture(fixtures()[0], tmp_path / "fixture")
    (prepared.model_workspace / "source.py").write_text(prepared.fixture.reference)
    acceptance = accept_model_workspace(prepared)
    assert acceptance["accepted"] is True
    output = tmp_path / "evidence"
    output.mkdir()
    candidate = output / "candidate"
    shutil.copytree(prepared.candidate_workspace, candidate)
    (output / "trials.json").write_text(
        json.dumps(
            {
                "trials": [
                    {
                        "task_id": prepared.fixture.task_id,
                        "candidate_source": "candidate",
                        "candidate_tree_digest": _tree_digest(candidate),
                        "acceptance": _acceptance_summary(acceptance),
                    }
                ]
            }
        )
    )

    assert _replay_candidates(output, {"suite": "holdout"}) == []
    assert _replay_candidates(output, {"suite": "development"}) == [
        f"candidate_metadata_invalid:{prepared.fixture.task_id}"
    ]
