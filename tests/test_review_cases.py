"""Replay the four local references and an optional Feishu case without a model or user profile.

The historical run needs Git history, ripgrep and an editable dev installation.
Run it explicitly with uv run pytest -m external_runtime tests/test_review_cases.py.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from rincode.maintenance.handoff import recheck
from rincode.maintenance.review import ReviewService
from rincode.maintenance.review_inputs import ReviewError, load_inputs
from scripts import prepare_review_cases as cases


def test_existing_destination_is_never_reused(tmp_path: Path):
    existing = tmp_path / "index.json"
    existing.write_bytes(b"prior results")
    with pytest.raises(FileExistsError):
        cases.prepare(tmp_path)
    assert existing.read_bytes() == b"prior results"


def test_missing_ripgrep_is_an_error_not_a_skipped_test(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    output = tmp_path / "cases"
    with pytest.raises(RuntimeError, match="ripgrep"):
        cases.prepare(output)
    assert not output.exists()


def test_missing_history_does_not_create_an_incomplete_suite(tmp_path: Path, monkeypatch):
    def missing(*args):
        raise RuntimeError("missing history")

    monkeypatch.setattr(shutil, "which", lambda name: str(tmp_path / name))
    monkeypatch.setattr(cases, "_git", missing)
    output = tmp_path / "cases"
    with pytest.raises(RuntimeError, match="missing history"):
        cases.prepare(output)
    assert not output.exists()


@pytest.fixture(scope="module")
def historical_cases(tmp_path_factory):
    directory = tmp_path_factory.mktemp("review") / "cases"
    cases.prepare(directory)
    index = json.loads((directory / "index.json").read_bytes())
    assert index["schema"] == "rincode.review-cases.v1"
    assert [item["id"] for item in index["cases"]] == ["grep", "pagination", "whitespace", "catalog"]
    return {item["id"]: (directory / item["id"], item) for item in index["cases"]}


@pytest.mark.external_runtime
@pytest.mark.parametrize(
    ("name", "commit", "count", "failures"),
    [
        ("grep", "431e0d1", 4, 4),
        ("pagination", "cee9071", 5, 4),
        ("whitespace", "ccf3d05", 9, 5),
        ("catalog", None, 4, 3),
    ],
)
@pytest.mark.asyncio
async def test_history_reproduces_then_exports_and_rechecks(
    historical_cases, name, commit, count, failures, tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("RINCODE_HOME", str(tmp_path / "reviewer"))
    folder, meta = historical_cases[name]
    assert (meta["fix_commit"] or "")[:7] == (commit or "")
    assert meta["test_count"] == count
    assert sum(meta["expected_failures"].values()) == failures
    assert (folder / "instruction.txt").read_text(encoding="utf-8").strip() == meta["instruction"]
    manifest = folder / "task.json"
    inputs = load_inputs(manifest)
    assert Path(inputs.task.command[0]).samefile(sys.executable)
    assert inputs.task.command[1:] == ("-I", "-B", "run_case.py")
    assert inputs.visible == inputs.writable == {meta["source"]}
    assert hashlib.sha256(manifest.read_bytes()).hexdigest() == meta["manifest_sha256"]
    assert {key: hashlib.sha256(data).hexdigest() for key, data in inputs.files.items()} == meta["project_sha256"]
    for protected in inputs.task.protected_paths:
        with pytest.raises(ReviewError):
            inputs.candidate({protected: "changed"})
    overlay = inputs.read_overlay(folder / "reference")
    assert set(overlay) == {meta["source"]}
    assert hashlib.sha256(overlay[meta["source"]].encode()).hexdigest() == meta["reference_sha256"]

    service = ReviewService(inputs.task.workspace)
    proposal = await service.propose(
        inputs, request_id=name, instruction=meta["instruction"], source="import", overlay=overlay
    )
    target = proposal["id"], proposal["digest"]
    assert proposal["changed_paths"] == [meta["source"]]
    assert proposal["provider_calls"] == 0
    result = service.verify(*target, trust_local=True)
    assert result["state"] == "verified", result["reason"]
    assert result["checks"]["baseline"]["exit_code"] == 1
    assert result["checks"]["candidate"]["exit_code"] == 0
    service.decide(*target, "approve")
    bundle = service.export(*target)

    # The recipient needs only the manifest, original project and handed-off
    # files. No reference solution or reviewer journal is copied.
    recipient = tmp_path / "recipient"
    shutil.copytree(folder / "project", recipient / "project")
    local_manifest = shutil.copyfile(manifest, recipient / "task.json")
    monkeypatch.setenv("RINCODE_HOME", str(tmp_path / "other-home"))
    received = recheck(local_manifest, Path(bundle["path"]), bundle["receipt_sha256"], trust_local=True)
    assert received["state"] == "verified", received["reason"]
    assert received["patch_sha256"] == proposal["patch_sha256"]
    assert load_inputs(manifest).files == load_inputs(local_manifest).files == inputs.files


@pytest.mark.external_runtime
@pytest.mark.asyncio
async def test_feishu_holdout_accepts_only_the_source_overlay(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("RINCODE_HOME", str(tmp_path / "reviewer"))
    directory = tmp_path / "cases"
    index = cases.prepare(directory, case_id="feishu", omit_reference=True)
    [meta] = index["cases"]
    folder = directory / "feishu"
    assert meta["test_count"] == 6 and sum(meta["expected_failures"].values()) == 2
    assert meta["reference_sha256"] is None and not (folder / "reference").exists()
    inputs = load_inputs(folder / "task.json")
    assert inputs.visible == inputs.writable == {meta["source"]}
    service = ReviewService(inputs.task.workspace)
    proposal = await service.propose(
        inputs,
        request_id="feishu",
        instruction=meta["instruction"],
        source="import",
        overlay={meta["source"]: (cases.ROOT / meta["source"]).read_text(encoding="utf-8")},
    )
    result = service.verify(proposal["id"], proposal["digest"], trust_local=True)
    assert result["state"] == "verified", result["reason"]
    assert result["checks"]["baseline"]["marker_found"] is True
    assert result["checks"]["candidate"]["marker_found"] is True


@pytest.mark.external_runtime
@pytest.mark.parametrize("problem", ["skipped", "missing", "environment", "wrong_failure"])
def test_runner_rejects_invalid_outcomes(historical_cases, tmp_path: Path, problem: str):
    folder, meta = historical_cases["pagination"]
    project = shutil.copytree(folder / "project", tmp_path / "project")
    suite = project / meta["selector"]
    if problem == "skipped":
        suite.write_text(
            "import pytest\npytestmark = pytest.mark.skip\n" + suite.read_text(encoding="utf-8"), encoding="utf-8"
        )
    elif problem == "missing":
        suite.write_text("def test_only_one(): pass\n", encoding="utf-8")
    elif problem == "environment":
        suite.write_text(
            suite.read_text(encoding="utf-8").replace(
                "assert result.startswith(", "raise OSError('unavailable')\n    assert result.startswith("
            ),
            encoding="utf-8",
        )
    else:
        suite.write_text(
            suite.read_text(encoding="utf-8").replace(
                "test_page_before_oversized_line_can_continue", "test_unrelated_issue"
            ),
            encoding="utf-8",
        )
    result = subprocess.run(
        [sys.executable, "-I", "-B", "run_case.py"],
        cwd=project,
        env={"HOME": str(tmp_path), "PATH": os.defpath, "TMPDIR": str(tmp_path)},
        timeout=30,
        capture_output=True,
    )
    assert result.returncode == 2, result.stderr
    assert b"REPRODUCED" not in result.stdout and b"VERIFIED" not in result.stdout
