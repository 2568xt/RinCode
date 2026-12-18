"""Exhaust all binary three-run schedules under one controlled test.

No model, no checkout changes, no product credentials. A shared counter in each
fresh fixture feeds a reproducible sequence across independent subprocesses.
The counter is test instrumentation, not part of the product.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import itertools
import json
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from rincode.maintenance.gate import check_patch, evaluate
from rincode.maintenance.patches import build_patch
from rincode.maintenance.review_inputs import load_inputs

WHEEL = "edf1886209c2b7dafe35b5bf1708d6ec40ccf6c6b357f0f02807efcec0204c99"
SEQUENCES = ["".join(seq) for seq in itertools.product("FP", repeat=3)]
POLICIES = {"pytest": [], "retry": ["--reruns", "2"], "retry_strict": ["--reruns", "2", "--fail-on-flaky"]}
DRIVER = """
import os,sys
from pathlib import Path
os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
import pytest
args = ["--noconftest", "--rootdir=.", "-p", "no:cacheprovider", "-q", "--tb=short", "-s"]
if len(sys.argv)>1:
    sys.path.insert(0, sys.argv[1])
    import pytest_rerunfailures
    args += ["-p", "pytest_rerunfailures", *sys.argv[2:]]
raise SystemExit(pytest.main([*args, "test_change.py"]))
"""
TEST = r"""
from pathlib import Path

def test_target():
    side = Path("side.txt").read_text().strip()
    counter = Path({directory!r}) / (side + ".seen")
    sequence = {seq!r}[side]
    step = sequence[len(counter.read_text()) if counter.exists() else 0]
    with counter.open("a") as f:
        f.write(step)
    if step == "F":
        print("TARGET_BROKEN")
        assert False, "the controlled fault fired"
    print("TARGET_OK")
"""


def fixture(folder: Path, old: str, new: str, *, legacy: bool = False):
    project = folder / "project"
    project.mkdir(parents=True, exist_ok=False)
    (project / "side.txt").write_text("old\n")
    (project / "run.py").write_text(DRIVER)
    (project / "test_change.py").write_text(TEST.format(directory=str(folder.resolve()), seq={"old": old, "new": new}))
    manifest = folder / "task.json"
    manifest.write_text(
        json.dumps(
            {
                "workspace": "project",
                "files": ["side.txt", "test_change.py", "run.py"],
                "allowed_paths": ["side.txt"],
                "protected_paths": ["test_change.py", "run.py"],
                "command": ["@python", "-I", "-B", "run.py"],
                "failure_marker": "TARGET_BROKEN",
                "success_marker": "TARGET_OK",
                "timeout_seconds": 15,
                **({} if legacy else {"verification_runs": 3}),
            },
            indent=2,
        )
        + "\n"
    )
    inputs = load_inputs(manifest)
    artifact = build_patch(inputs, inputs.candidate({"side.txt": "new\n"}))
    (folder / "fix.patch").write_bytes(artifact["diff"].encode())
    return inputs, artifact


def reruns(out: Path, wheel: Path, new: str) -> dict:
    values = {}
    for label, flags in POLICIES.items():
        root = out / label / new
        root.mkdir(parents=True, exist_ok=False)
        (root / "side.txt").write_text("new\n")
        (root / "run.py").write_text(DRIVER)
        (root / "test_change.py").write_text(TEST.format(directory=str(root.resolve()), seq={"new": new}))
        args = [sys.executable, "-I", "-B", "run.py"]
        if flags:
            args.extend([str(wheel.resolve()), *flags])
        proc = subprocess.run(args, cwd=root, capture_output=True, timeout=20, text=True)
        if proc.returncode not in {0, 1, 7} or not (root / "new.seen").exists():
            raise RuntimeError((label, new, proc.returncode, proc.stdout[-350:], proc.stderr[-350:]))
        seen = (root / "new.seen").read_text()
        expected = new[:1] if not flags else new[: new.index("P") + 1] if "P" in new else new
        if seen != expected:
            raise RuntimeError((label, new, seen))
        values[label] = {"exit_code": proc.returncode, "observed": seen}
    return values


def pair(out: Path, seqs: tuple[str, str]) -> dict:
    old, new = seqs
    root = out / (old + "_" + new)
    legacy, patch = fixture(root / "once", old, new, legacy=True)
    once = evaluate(legacy, patch["diff"], patch["candidate_sha256"])
    if (once["state"] == "verified") != (old[0] == "F" and new[0] == "P"):
        raise RuntimeError(("single-run mismatch", seqs, once))
    inputs, _ = fixture(root / "gate", old, new)
    strict = check_patch(inputs.manifest, root / "gate/fix.patch", trust_local=True)
    expected = "inconclusive" if old != "FFF" else "verified" if new == "PPP" else "failed"
    if strict["state"] != expected or any(
        (root / "gate" / (side + ".seen")).read_text() != seq for side, seq in zip(("old", "new"), seqs, strict=True)
    ):
        raise RuntimeError(("repeat mismatch", seqs, strict))
    return {
        "old": old,
        "new": new,
        "once": once["state"],
        "gate": strict["state"],
        "reason": strict["reason"],
        "reproduced": strict["reproduced"],
        "passed": strict["passed"],
        "once_commands": sum(c["status"] != "not_run" for c in once["checks"].values()),
        "gate_commands": sum(t[s]["status"] != "not_run" for t in strict["trials"] for s in ("baseline", "candidate")),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="Unused output directory")
    parser.add_argument("wheel", type=Path, help="Original pytest-rerunfailures 16.7 universal wheel")
    parser.add_argument("--workers", type=int, default=2, choices=(1, 2, 3))
    args = parser.parse_args()
    if hashlib.sha256(args.wheel.read_bytes()).hexdigest() != WHEEL:
        raise ValueError("Expected the pinned pytest-rerunfailures wheel")
    out = args.out.resolve()
    out.mkdir(exist_ok=False)
    plan = dict(
        python=sys.version.split()[0],
        pytest=pytest.__version__,
        pytest_rerunfailures="16.7",
        reruns_wheel_sha256=WHEEL,
        commands=POLICIES,
        sequences=SEQUENCES,
        combinations=64,
        workers=args.workers,
        rule="FFF in old and PPP in new. Consider a mixed or clean baseline inconclusive.",
    )
    (out / "plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    with ThreadPoolExecutor(args.workers) as pool:
        actual = dict(zip(SEQUENCES, pool.map(lambda s: reruns(out, args.wheel, s), SEQUENCES), strict=True))
        (out / "plugin.json").write_text(json.dumps(actual, indent=2) + "\n")
        rows = []
        with (out / "pairs.csv").open("x", newline="") as stream:
            for r in pool.map(lambda s: pair(out, s), itertools.product(SEQUENCES, repeat=2)):
                r.update({k + "_exit": v["exit_code"] for k, v in actual[r["new"]].items()})
                if not rows:
                    writer = csv.DictWriter(stream, fieldnames=list(r))
                    writer.writeheader()
                writer.writerow(r)
                stream.flush()
                rows.append(r)
                if len(rows) % 8 == 0:
                    print(len(rows), "pairs checked", flush=True)
    summary = {
        "pairs": len(rows),
        "candidate_only_8_schedules": {k: sum(v[k]["exit_code"] == 0 for v in actual.values()) for k in POLICIES},
        "once": dict(Counter(r["once"] for r in rows)),
        "gate": dict(Counter(r["gate"] for r in rows)),
        "once_positive_then_gate": dict(Counter(r["gate"] for r in rows if r["once"] == "verified")),
        "test_commands": {k: sum(r[k] for r in rows) for k in ("once_commands", "gate_commands")},
        "note": "Controlled binary schedules, not estimated real-world frequency, accuracy or model quality.",
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
