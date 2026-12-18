"""Policy, exact Git inputs, repeated checks and the two consumer paths."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rincode.cli.maintenance_commands import maintenance_app
from rincode.maintenance.gate import check_patch
from rincode.maintenance.handoff import recheck
from rincode.maintenance.patches import build_patch
from rincode.maintenance.report import summarize
from rincode.maintenance.review import ReviewService
from rincode.maintenance.review_inputs import ReviewError, load_inputs

# An external counter is intentional in this controlled fixture. Each run gets a fresh copy.
DRIVER = """
from pathlib import Path
import time
old = Path('code.txt').read_text() == 'old'
counter = Path({folder!r}) / ('old.count' if old else 'new.count')
seq = {old!r} if old else {new!r}
index = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(index + 1))
step = seq[index % len(seq)]
assert not Path('scratch').exists()
Path('scratch').write_text('copy only')
print("PRIVATE_RESULT_DO_NOT_STORE")
if step == 'F':
    raise SystemExit('target failed')
if step == 'E':
    raise SystemExit('unrelated failure')
if step == 'M':
    Path('code.txt').write_text('other')
if step == 'T':
    time.sleep(5)
if step == 'X':
    raise SystemExit(2)
if step != 'S':
    print('target passed')
"""


def make_task(tmp_path: Path, old="FFF", new="PPP", **values):
    root = tmp_path / "project"
    root.mkdir()
    (root / "code.txt").write_text("old")
    (root / "test.py").write_text(DRIVER.format(folder=str(tmp_path), old=old, new=new))
    task = {
        "workspace": "project",
        "files": ["code.txt", "test.py"],
        "allowed_paths": ["code.txt"],
        "protected_paths": ["test.py"],
        "command": ["@python", "-I", "-B", "test.py"],
        "verification_runs": 3,
        "failure_marker": "target failed",
        "success_marker": "target passed",
        "timeout_seconds": 3,
        **values,
    }
    manifest = tmp_path / "task.json"
    manifest.write_text(json.dumps(task))
    inputs = load_inputs(manifest)
    patch = tmp_path / "edit.patch"
    patch.write_text(build_patch(inputs, inputs.candidate({"code.txt": "new"}))["diff"])
    return manifest, patch


def submitted(manifest: Path):
    inputs = load_inputs(manifest)
    review = ReviewService(inputs.task.workspace)
    record = asyncio.run(
        review.propose(inputs, request_id="task-1", instruction="修复", source="import", overlay={"code.txt": "new"})
    )
    return review, (record["id"], record["digest"])


@pytest.mark.parametrize(
    ("old", "new", "state", "reason", "expected", "code"),
    [
        ("FFF", "PPP", "verified", "baseline_failed_candidate_passed", (3, 3), 0),
        ("FPP", "PPP", "inconclusive", "baseline_unstable", (1, 3), 3),
        ("PPF", "PPP", "inconclusive", "baseline_unstable", (1, 3), 3),
        ("PPP", "PPP", "inconclusive", "baseline_did_not_fail", (0, 3), 3),
        ("FFF", "PFP", "failed", "candidate_unstable", (3, 2), 1),
        ("FFF", "FFF", "failed", "candidate_did_not_pass", (3, 0), 1),
        ("E", "P", "inconclusive", "baseline_marker_missing", (0, 0), 3),
        ("X", "P", "inconclusive", "baseline_unexpected_exit", (0, 0), 3),
        ("F", "X", "inconclusive", "candidate_unexpected_exit", (1, 0), 3),
        ("F", "S", "inconclusive", "candidate_marker_missing", (1, 0), 3),
        ("F", "M", "inconclusive", "candidate_mutated_inputs", (1, 0), 3),
        ("M", "P", "inconclusive", "baseline_mutated_inputs", (0, 0), 3),
    ],
)
def test_gate_cli_does_not_cherry_pick(tmp_path, monkeypatch, old, new, state, reason, expected, code):
    monkeypatch.setenv("RINCODE_HOME", str(tmp_path / "state"))
    manifest, patch = make_task(tmp_path, old, new)
    result = CliRunner().invoke(
        maintenance_app, ["gate", "--manifest", str(manifest), "--patch", str(patch), "--trust-local"]
    )
    assert result.exit_code == code, result.output
    data = json.loads(result.stdout)
    assert data["schema"] == "rincode.gate.v1"
    assert (data["state"], data["reason"]) == (state, reason)
    assert (data["reproduced"], data["passed"]) == expected
    assert len(data["trials"]) == (3 if expected in {(3, 3), (3, 2), (3, 0), (1, 3), (0, 3)} else 1)
    assert data["input_patch_sha256"] == hashlib.sha256(patch.read_bytes()).hexdigest()
    assert "PRIVATE_RESULT_DO_NOT_STORE" not in result.output and str(tmp_path) not in result.output
    assert "diff" not in data and data["checks"] is None
    assert (tmp_path / "project/code.txt").read_text() == "old"
    assert not (tmp_path / "project/scratch").exists() and not (tmp_path / "state").exists()


@pytest.mark.external_runtime
def test_real_shutdown_probe_separates_quiet_return_and_cleanup(tmp_path, monkeypatch):
    """The same closed-loop exception can be hidden without closing the abandoned coroutine."""
    from benchmarks.repair_gate import replay_shutdown
    from benchmarks.repair_gate.prepare_shutdown import prepare

    root = tmp_path / "shutdown"
    prepare(root)
    with pytest.raises(FileExistsError):
        prepare(root)
    monkeypatch.setattr(replay_shutdown, "HERE", root)
    context = json.loads((root / "context.json").read_bytes())
    inputs = load_inputs(root / "cleanup.json")
    other = load_inputs(root / "exception.json")
    assert inputs.base_sha256 == other.base_sha256 and inputs.contract_sha256 != other.contract_sha256
    for variant, error, state in [
        ("base", "Event loop is closed", "CORO_CREATED"),
        ("archived", None, "CORO_CREATED"),
        ("working", None, "CORO_CLOSED"),
    ]:
        result = replay_shutdown.diagnose(inputs, variant, context)
        assert result == {"exception": error, "coroutine": state}


@pytest.mark.parametrize("old,new,reason", [("T", "P", "baseline_timeout"), ("F", "T", "candidate_timeout")])
def test_timeout_is_inconclusive(tmp_path, old, new, reason):
    manifest, patch = make_task(tmp_path, old, new, timeout_seconds=1)
    result = check_patch(manifest, patch, trust_local=True)
    assert result["reason"] == reason and result["state"] == "inconclusive"
    assert len(result["trials"]) == 1


@pytest.mark.parametrize(
    "override",
    [
        {"verification_runs": 0},
        {"verification_runs": 6},
        {"verification_runs": True},
        {"verification_runs": "2"},
        {"failure_marker": " "},
        {"failure_marker": "target passed"},
        {"success_marker": ""},
    ],
)
def test_invalid_policy(tmp_path, override):
    with pytest.raises(ReviewError):
        make_task(tmp_path, **override)


def test_old_identity_and_trust_contract(tmp_path):
    manifest, patch = make_task(tmp_path, verification_runs=1)
    original = load_inputs(manifest)
    task = json.loads(manifest.read_bytes())
    task.pop("verification_runs")
    manifest.write_text(json.dumps(task))
    legacy = load_inputs(manifest)
    assert (legacy.policy_sha256, legacy.contract_sha256) == (original.policy_sha256, original.contract_sha256)
    with pytest.raises(ReviewError, match="verification_runs"):
        check_patch(manifest, patch, trust_local=True)
    manifest.write_text(json.dumps({**task, "verification_runs": 2}))
    assert load_inputs(manifest).contract_sha256 != legacy.contract_sha256
    args = ["gate", "--manifest", str(manifest), "--patch", str(patch)]
    result = CliRunner().invoke(maintenance_app, args)
    assert result.exit_code == 2 and "--trust-local" in result.output
    patch.write_text(patch.read_text().replace("code.txt", "test.py"))
    assert CliRunner().invoke(maintenance_app, [*args, "--trust-local"]).exit_code == 2
    assert not (tmp_path / "old.count").exists()


def test_inconclusive_cannot_be_approved_or_replayed_as_success(tmp_path, monkeypatch):
    monkeypatch.setenv("RINCODE_HOME", str(tmp_path / "state"))
    manifest, _ = make_task(tmp_path, "FPP")
    service, target = submitted(manifest)
    result = service.verify(*target, trust_local=True)
    assert result["state"] == "inconclusive" and result["passed"] == 3 and result["reproduced"] == 1
    assert submitted(manifest)[1] == target
    assert service.get(target[0])["trials"] == result["trials"]
    assert service.journal.page(state="inconclusive")["total"] == 1
    for op in [
        lambda: service.decide(*target, "approve"),
        lambda: service.export(*target),
        lambda: service.verify(*target, trust_local=True),
    ]:
        with pytest.raises(ReviewError):
            op()
    assert (tmp_path / "old.count").read_text() == "3"
    summary = summarize(service.journal)["by_source"]["import"]
    assert summary["reached"]["verified"] == 0 and summary["current_states"] == {"inconclusive": 1}
    assert summary["failure_reasons"] == {}
    assert summary["inconclusive_reasons"] == {"baseline_unstable": 1}
    duration = sum(trial[side]["duration_ms"] for trial in result["trials"] for side in ("baseline", "candidate"))
    assert summary["verification_command_ms"]["p95"] == round(duration, 3)


def test_recheck_cannot_lower_rounds_or_reuse_reviewer_observations(tmp_path, monkeypatch):
    monkeypatch.setenv("RINCODE_HOME", str(tmp_path / "state"))
    manifest, _ = make_task(tmp_path, "FFFFPP")
    service, target = submitted(manifest)
    assert service.verify(*target, trust_local=True)["state"] == "verified"
    service.decide(*target, "approve")
    exported = service.export(*target)
    monkeypatch.setenv("RINCODE_HOME", str(tmp_path / "receiver-state"))

    def independent():
        return recheck(manifest, Path(exported["path"]), exported["receipt_sha256"], trust_local=True)

    result = independent()
    assert result["state"] == "inconclusive" and result["reproduced"] == 1
    assert (tmp_path / "new.count").read_text() == "6"
    manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "verification_runs": 1}))
    with pytest.raises(ReviewError, match="清单或基线"):
        independent()
    with pytest.raises(ReviewError):
        service.export(*target)


@pytest.mark.parametrize("path", ["project/code.txt", "task.json", "edit.patch"])
def test_input_drift(tmp_path, path):
    manifest, patch = make_task(tmp_path)
    test = tmp_path / "project/test.py"
    test.write_text(
        f"from pathlib import Path\nPath({str(tmp_path / path)!r}).write_text('changed')\n" + test.read_text()
    )
    result = check_patch(manifest, patch, trust_local=True)
    assert result["state"] == "inconclusive"
    expected = "patch_changed_during_verification" if path == "edit.patch" else "inputs_changed_during_verification"
    assert result["reason"] == expected


@pytest.mark.parametrize("count", [2, 5])
def test_repeated_runs_respect_the_exact_contract(tmp_path, count):
    manifest, patch = make_task(tmp_path, verification_runs=count)
    result = check_patch(manifest, patch, trust_local=True)
    assert result["state"] == "verified"
    assert result["reproduced"] == result["passed"] == len(result["trials"]) == count
    assert (tmp_path / "old.count").read_text() == (tmp_path / "new.count").read_text() == str(count)


def test_short_git_indexes_have_a_distinct_input_digest(tmp_path):
    import re

    manifest, patch = make_task(tmp_path)
    canonical = hashlib.sha256(patch.read_bytes()).hexdigest()
    short = re.sub(r"^index (\w{7})\w+\.\.(\w{7})\w+ ", r"index \1..\2 ", patch.read_text(), flags=re.M)
    patch.write_text(short)
    data = check_patch(manifest, patch, trust_local=True)
    assert data["state"] == "verified"
    assert data["input_patch_sha256"] != canonical == data["patch_sha256"]
    assert data["input_patch_sha256"] == hashlib.sha256(patch.read_bytes()).hexdigest()
