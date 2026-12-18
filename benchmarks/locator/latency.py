"""Compare cache reuse and full index reconstruction on the same local Django snapshot."""

from __future__ import annotations

import argparse
import io
import json
import statistics
import time
from pathlib import Path

from benchmarks.locator.predict import QUERY_SHA256, checksum, git, tree
from rincode.locator.workspace import WorkspaceIndex

CASE = "django__django-14089"


def copy_python_files(repo: Path, commit: str, target: Path) -> list[str]:
    """Materialize only ordinary .py files as data. Never run or import their code."""
    paths = list(tree(repo, commit).items())
    target.mkdir(exist_ok=False)
    for start in range(0, len(paths), 100):
        batch = paths[start : start + 100]
        stream = io.BytesIO(git(repo, "cat-file", "--batch", stdin="".join(f"{sha}\n" for _, sha in batch).encode()))
        for name, sha in batch:
            oid, kind, size = stream.readline().split()
            contents = stream.read(int(size))
            if oid.decode() != sha or kind != b"blob" or len(contents) != int(size) or stream.read(1) != b"\n":
                raise ValueError("Unexpected Git blob")
            path = target / name
            if not path.resolve().is_relative_to(target.resolve()) or "\\" in name:
                raise ValueError("Unexpected path")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as f:
                f.write(contents)
    return [p for p, _ in paths]


def measure(data: Path, output: Path, rounds: int = 20) -> None:
    query_file = data / "queries.jsonl"
    if checksum(query_file) != QUERY_SHA256 or not 1 <= rounds <= 200:
        raise ValueError("Expected the frozen query set and 1–200 rounds.")
    django = [
        r for r in map(json.loads, query_file.read_text(encoding="utf-8").splitlines()) if r["repo"] == "django/django"
    ]
    anchor = next(r for r in django if r["instance_id"] == CASE)
    output.mkdir(exist_ok=False)
    base = output / "python-tree"
    paths = copy_python_files(data / "repos" / "django__django.git", anchor["base_commit"], base)
    cached = WorkspaceIndex(base)
    warm = cached.search(anchor["problem_statement"])
    if warm.indexed != len(paths):
        raise ValueError("Snapshot includes files not indexed by the workspace")
    print(f"{len(paths)} files, first result {warm.matches[0].path}:{warm.matches[0].line}", flush=True)
    trials = []
    # Alternate the timed order to balance file-system cache and scheduling effects.
    for i, row in enumerate(django[:rounds]):
        edited = paths[(i + 1) * len(paths) // (rounds + 1)]
        with (base / edited).open("ab") as stream:
            stream.write(b"\n# local benchmark change\n")
        order = ("full", "incremental") if i % 2 == 0 else ("incremental", "full")
        trial = {"id": row["instance_id"], "edited": edited, "first": order[0]}
        outputs = {}
        for method in order:
            tic = time.perf_counter_ns()
            idx = cached if method == "incremental" else WorkspaceIndex(base)
            result = idx.search(row["problem_statement"])
            trial[method] = (time.perf_counter_ns() - tic) / 1e6
            outputs[method] = result.matches
            if result.indexed != warm.indexed or result.reused != (warm.indexed - 1 if method == "incremental" else 0):
                raise ValueError("Unexpected refresh count")
        if outputs["incremental"] != outputs["full"]:
            raise ValueError("Different ranked outputs")
        trial["equal"] = True
        trials.append(trial)
        print(i + 1, round(trial["full"]), round(trial["incremental"]), flush=True)
    summary = {
        "anchor": CASE,
        "commit": anchor["base_commit"],
        "files": warm.indexed,
        "warm_first": warm.matches[0].path,
        "rounds": len(trials),
        "change": "one file, comment only in a new local copy",
        "medians_ms": {m: statistics.median(t[m] for t in trials) for m in ("full", "incremental")},
        "trials": trials,
    }
    (output / "timings.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(summary["medians_ms"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--rounds", type=int, default=20)
    args = parser.parse_args()
    measure(args.data, args.output, args.rounds)
