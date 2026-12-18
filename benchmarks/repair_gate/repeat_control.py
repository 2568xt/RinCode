"""Use a second, always-repeat pytest control against saved paired gate results.

This opt-in benchmark validates the wheel digest and loads the plugin in a
subprocess. One pytest command per distinct schedule and side, then join the
results. This is not an accuracy score or a benchmark of hosted CI providers.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import itertools
import json
import subprocess
import sys
from pathlib import Path

import pytest

from benchmarks.repair_gate.compare import SEQUENCES, TEST

PINNED = "c1738b4e412a6f3b3b9e0b8b29fcd7a423e50f87381ad9307ef6f5a8601139f3"
RUN = """
import os, sys
from pathlib import Path
os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
sys.path.insert(0, sys.argv[1])
import pytest
import pytest_repeat
if not Path(pytest_repeat.__file__).is_relative_to(Path(sys.argv[1])):
    raise RuntimeError("Unexpected pytest-repeat source")
raise SystemExit(pytest.main(["--noconftest", "-p", "no:cacheprovider", "-p", "pytest_repeat",
                              "--rootdir=.", "-q", "--tb=short", "--count=3", "test_change.py"]))
"""


def run_one(out: Path, wheel: Path, side: str, sequence: str) -> dict:
    folder = out / (side + "_" + sequence)
    folder.mkdir()
    (folder / "side.txt").write_text(side)
    (folder / "test_change.py").write_text(TEST.format(directory=str(folder), seq={side: sequence}))
    (folder / "run.py").write_text(RUN)
    result = subprocess.run(
        [sys.executable, "-I", "-B", "run.py", str(wheel)], cwd=folder, capture_output=True, timeout=20
    )
    trace = folder / f"{side}.seen"
    seen = trace.read_text() if trace.exists() else ""
    if result.returncode != int("F" in sequence) or seen != sequence:
        raise RuntimeError((side, sequence, result.returncode, seen, result.stderr[-200:]))
    return {"observed": seen, "exit_code": result.returncode}


def compare(wheel: Path, paired: Path, out: Path):
    if hashlib.sha256(wheel.read_bytes()).hexdigest() != PINNED:
        raise ValueError("Expected the original pytest-repeat 0.9.4 wheel")
    raw = paired.read_bytes()
    rows = list(csv.DictReader(raw.decode().splitlines()))
    if len(rows) != 64 or {(r["old"], r["new"]) for r in rows} != set(itertools.product(SEQUENCES, repeat=2)):
        raise ValueError("Expected all 64 unique paired schedules")
    out.mkdir(exist_ok=False)
    data = {side: {s: run_one(out, wheel, side, s) for s in SEQUENCES} for side in ("old", "new")}
    pairs = []
    for row in rows:
        old, new = data["old"][row["old"]], data["new"][row["new"]]
        # One common CI shortcut: check the two commands' exit statuses alone.
        by_exit = old["exit_code"] == 1 and new["exit_code"] == 0
        # A custom policy can also examine individual outcomes from the test reports.
        policy = "inconclusive" if old["observed"] != "FFF" else "verified" if new["observed"] == "PPP" else "failed"
        pairs.append(dict(old=row["old"], new=row["new"], by_exit=by_exit, explicit_policy=policy, gate=row["gate"]))
    summary = dict(
        python=sys.version.split()[0],
        pytest=pytest.__version__,
        pytest_repeat="0.9.4",
        wheel_sha256=PINNED,
        pairs_csv_sha256=hashlib.sha256(raw).hexdigest(),
        flag="--count=3",
        executions=16,
        new_passed=sum(r["exit_code"] == 0 for r in data["new"].values()),
        by_exit_eligible=sum(p["by_exit"] for p in pairs),
        explicit_policy_agrees=sum(p["explicit_policy"] == p["gate"] for p in pairs),
        paired_combinations=len(pairs),
    )
    (out / "repeat.json").write_text(json.dumps(dict(summary=summary, observations=data, pairs=pairs), indent=2) + "\n")
    print(json.dumps(summary))
    if summary["explicit_policy_agrees"] != 64:
        raise RuntimeError("Custom paired criterion and gate disagree")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("pairs_csv", type=Path)
    parser.add_argument("new_folder", type=Path)
    args = parser.parse_args()
    compare(args.wheel.resolve(strict=True), args.pairs_csv, args.new_folder.resolve())
