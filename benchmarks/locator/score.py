"""Score frozen rankings against original file paths in reference changes, without running project code."""

from __future__ import annotations

import argparse
import json
import re
import statistics
from pathlib import Path

from benchmarks.locator.predict import QUERY_SHA256, checksum
from benchmarks.locator.prepare import pages

METHODS = ("bm25", "bm25_prior", "locator")
NO_FILENAME = re.compile(r"\.py\b", re.I)


def original_paths(diff: str) -> set[str]:
    """Read Git old-path headers before hunks. Ignore added files, which cannot be retrieved."""
    paths = set()
    for part in re.split(r"^diff --git ", diff, flags=re.M)[1:]:
        header = part.split("\n@@", 1)[0]
        if "\nnew file mode " in header or "\n--- /dev/null" in header:
            continue
        old = re.search(r"^--- a/([^\t\n]+)", header, flags=re.M)
        if old:
            paths.add(old[1])
        else:
            renamed = re.search(r"^rename from (.+)$", header, flags=re.M)
            if not renamed:
                raise ValueError("A change lacks an old-file header")
            paths.add(renamed[1])
    return paths


def validate(ranking: dict) -> None:
    for name in METHODS:
        top = ranking[name]
        if not isinstance(top, list) or len(top) > 10 or len(top) != len(set(top)):
            raise ValueError("Expected up to ten unique files")
        if any(not p.endswith(".py") or {"", ".", ".."} & set(p.split("/")) for p in top):
            raise ValueError("Expected relative Python paths")


def evaluate(rows: list[dict], results: Path) -> list[dict]:
    plan = json.loads((results / "plan.json").read_bytes())
    if plan["query_sha256"] != QUERY_SHA256 or plan["issues"] != len(rows):
        raise ValueError("Input or denominator mismatch")
    manifest = json.loads((results / "manifest.json").read_bytes())
    if {p.name: checksum(p) for p in results.glob("*.jsonl")} != manifest:
        raise ValueError("Ranking manifest mismatch")
    refs = {r["instance_id"]: r for r in rows}
    if len(refs) != len(rows):
        raise ValueError("Duplicate issue")
    seen = set()
    judgments = []
    for shard in sorted(results.glob("*.jsonl")):
        for line in shard.read_text(encoding="utf-8").splitlines():
            pred = json.loads(line)
            key = pred["instance_id"]
            row = refs[key]
            if key in seen or any(row[k] != pred[k] for k in ("repo", "base_commit")):
                raise ValueError("Duplicate or mismatched prediction")
            seen.add(key)
            validate(pred)
            truth = original_paths(row["patch"])
            ranks = {m: next((i for i, path in enumerate(pred[m], 1) if path in truth), None) for m in METHODS}
            judgments.append(
                {
                    "id": key,
                    "repo": row["repo"],
                    "files": pred["files"],
                    "no_explicit_py": not NO_FILENAME.search(row["problem_statement"]),
                    "target_count": len(truth),
                    "first_hit": ranks,
                }
            )
    if seen != set(refs):
        raise ValueError("Missing predictions")
    return judgments


def metrics(items: list[dict]) -> dict:
    out = {"n": len(items)}
    for k in (1, 3, 5, 10):
        indices = {m: {i for i, item in enumerate(items) if (item["first_hit"][m] or 11) <= k} for m in METHODS}
        out[f"top{k}"] = {
            m: {
                "count": len(hit),
                "percent": round(100 * len(hit) / len(items), 3),
                "locator_only": len(indices["locator"] - hit),
                "baseline_only": len(hit - indices["locator"]),
            }
            for m, hit in indices.items()
        }
    return out


def summarize(judgments: list[dict]) -> dict:
    sizes = [j["files"] for j in judgments]
    by_repo = {
        repo: metrics([j for j in judgments if j["repo"] == repo]) for repo in sorted({j["repo"] for j in judgments})
    }
    return {
        "all": metrics(judgments),
        "no_explicit_py": metrics([j for j in judgments if j["no_explicit_py"]]),
        "per_repo": by_repo,
        "files": {"min": min(sizes), "median": statistics.median(sizes), "max": max(sizes)},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("predictions", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    judged = evaluate(pages(args.data), args.predictions)
    result = summarize(judged)
    args.output.mkdir(exist_ok=False)
    (args.output / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    (args.output / "ranks.jsonl").write_text("".join(json.dumps(j) + "\n" for j in judged), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "per_repo"}))


if __name__ == "__main__":
    main()
