"""Replay real historical module changes, not model calls or a full test suite.

Uses the same local, explicitly trusted code as scripts/prepare_review_cases.py.
No repository files are edited. Case preparation requires local Git history.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
from pathlib import Path

from rincode.maintenance.gate import check_patch
from rincode.maintenance.patches import build_patch
from rincode.maintenance.review_inputs import load_inputs
from scripts import prepare_review_cases as cases


def replay_cases(out: Path):
    out.mkdir(exist_ok=False)
    rows = []
    for case in (*cases.CASES, cases.FEISHU):
        dest = out / case.name
        entry = cases.prepare(dest, case_id=case.name)["cases"][0]
        root = dest / case.name
        src = root / "task.json"
        manifest = root / "three.json"
        manifest.write_text(json.dumps({**json.loads(src.read_bytes()), "verification_runs": 3}, indent=2))
        inputs = load_inputs(manifest)
        changed = inputs.read_overlay(root / "reference")
        artifact = build_patch(inputs, inputs.candidate(changed))
        variants = {entry["reference_origin"]: artifact["diff"]}
        if case is cases.FEISHU:
            fixture = json.loads((cases.FIXTURES / "feishu_incomplete.json").read_bytes())
            if (
                fixture["base_sha256"] != inputs.base_sha256
                or hashlib.sha256(fixture["diff"].encode()).hexdigest() != fixture["patch_sha256"]
            ):
                raise ValueError("Stored historical change does not match its base")
            variants["archived_qwen3_4b"] = fixture["diff"]

        for kind, diff in variants.items():
            patch = root / (kind + ".patch")
            patch.write_bytes(diff.encode())
            report = check_patch(manifest, patch, trust_local=True)
            if kind == "archived_qwen3_4b" and (
                report["candidate_sha256"] != fixture["candidate_sha256"]
                or report["patch_sha256"] != fixture["patch_sha256"]
            ):
                raise ValueError("Stored historical candidate has changed")
            row = dict(
                case=case.name,
                source=case.source,
                origin=kind,
                base_commit=entry["base_commit"],
                fix_commit=entry["fix_commit"],
                selected_tests=case.count,
                expected_failures=sum(case.failures.values()),
                source_before_sha256=entry["base_sha256"],
                evidence=report,
            )
            rows.append(row)
            print(
                case.name, kind, report["state"], report["reason"], report["reproduced"], report["passed"], flush=True
            )

    results = dict(
        python=platform.python_version(),
        scope="selected module snapshots and fixed regression checks",
        historical_model_calls=0,
        records=rows,
    )
    (out / "history.json").write_text(json.dumps(results, indent=2) + "\n")
    for row in rows:
        expected = "failed" if row["origin"] == "archived_qwen3_4b" else "verified"
        if row["evidence"]["state"] != expected:
            raise RuntimeError(f"Unexpected outcome for {row['case']}: {row['evidence']['reason']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_folder", type=Path)
    parser.add_argument(
        "--trust-local", action="store_true", required=True, help="Run reviewed repository code locally"
    )
    replay_cases(parser.parse_args().new_folder)
