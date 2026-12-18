"""Repeat a trusted repair check without turning an occasional pass into an approval.

Both the journal and the stateless CLI use the policy in the maintainer's manifest.
Each observation retains only redacted execution metadata.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from rincode.maintenance.patches import build_patch, import_patch, run_pair
from rincode.maintenance.review_inputs import ReviewError, ReviewInputs, _read, confirm_runner, load_inputs


def _same_inputs(inputs: ReviewInputs) -> bool:
    try:
        current = load_inputs(inputs.manifest, project=inputs.task.workspace)
    except ReviewError:
        return False
    return current.policy_sha256 == inputs.policy_sha256 and current.base_sha256 == inputs.base_sha256


def _incomplete(pair: dict[str, Any], before: str, after: str, failure_exit_code: int) -> str:
    """Stop on invalid observations. Do not spend retries on an invalid setup."""
    baseline, candidate = pair["baseline"], pair["candidate"]
    if baseline["status"] in {"timeout", "error"}:
        return "baseline_" + baseline["status"]
    if before and not (before == "baseline_did_not_fail" and baseline["status"] == "passed"):
        return before
    if candidate["status"] == "error":
        return "candidate_error"
    if after and after != "candidate_did_not_pass":
        return after
    if candidate["status"] == "failed" and candidate["exit_code"] != failure_exit_code:
        return "candidate_unexpected_exit"
    if baseline["inputs_unchanged"] is not True or candidate["inputs_unchanged"] is not True:
        return "unconfirmed_inputs"
    return ""


def evaluate(inputs: ReviewInputs, patch: str, candidate_sha256: str) -> dict[str, Any]:
    """A journal entry, independent recheck and CI decision must use the same rule."""
    success = "baseline_failed_candidate_passed"
    if inputs.verification_runs == 1:
        checks, before, after = run_pair(inputs, patch, candidate_sha256)
        reason = before or after
        if not _same_inputs(inputs):
            reason = "inputs_changed_during_verification"
        return {"state": "failed" if reason else "verified", "reason": reason or success, "checks": checks}

    trials = []
    invalid = ""
    for _ in range(inputs.verification_runs):
        pair, before, after = run_pair(inputs, patch, candidate_sha256)
        trials.append(
            {
                **pair,
                "reproduced": not before and pair["baseline"]["inputs_unchanged"] is True,
                "passed": not after
                and pair["candidate"]["status"] == "passed"
                and pair["candidate"]["inputs_unchanged"] is True,
            }
        )
        invalid = _incomplete(pair, before, after, inputs.failure_exit_code)
        if not _same_inputs(inputs):
            invalid = "inputs_changed_during_verification"
        if invalid:
            break

    reproduced = sum(t["reproduced"] for t in trials)
    passed = sum(t["passed"] for t in trials)
    if invalid:
        state, reason = "inconclusive", invalid
    elif reproduced != inputs.verification_runs:
        state, reason = "inconclusive", "baseline_unstable" if reproduced else "baseline_did_not_fail"
    elif passed != inputs.verification_runs:
        state, reason = "failed", "candidate_unstable" if passed else "candidate_did_not_pass"
    else:
        state, reason = "verified", success
    return {
        "state": state,
        "reason": reason,
        # Avoid presenting a single successful pair as the whole evaluation to older clients.
        "checks": None,
        "verification_runs": inputs.verification_runs,
        "trials": trials,
        "reproduced": reproduced,
        "passed": passed,
    }


def check_patch(manifest: Path, patch: Path, *, trust_local: bool = False, vm_image: str = "") -> dict[str, Any]:
    """Validate one exact Git diff. No model, project database, approval or merge."""
    inputs = load_inputs(manifest)
    if inputs.verification_runs < 2:
        raise ReviewError("gate 需要清单设置 verification_runs 为 2 到 5，并指定失败和通过标记")
    confirm_runner(inputs.vm_image, trust_local=trust_local, vm_image=vm_image)
    overlay, original_hash = import_patch(inputs, patch)
    artifact = build_patch(inputs, inputs.candidate(overlay))
    result = evaluate(inputs, artifact["diff"], artifact["candidate_sha256"])
    try:
        unchanged = (
            not patch.is_symlink()
            and hashlib.sha256(_read(patch.parent.resolve(strict=True), patch.name)).hexdigest() == original_hash
        )
    except (OSError, ReviewError, RuntimeError):
        unchanged = False
    if not unchanged:
        result.update(state="inconclusive", reason="patch_changed_during_verification")
    return {
        "schema": "rincode.gate.v1",
        "input_patch_sha256": original_hash,
        "patch_sha256": artifact["patch_sha256"],
        "base_sha256": inputs.base_sha256,
        "candidate_sha256": artifact["candidate_sha256"],
        "contract_sha256": inputs.contract_sha256,
        "policy_sha256": inputs.policy_sha256,
        "changed_paths": artifact["changed_paths"],
        **result,
    }
