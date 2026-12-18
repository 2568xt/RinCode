"""Read query-only input and immutable Git trees. No reference diffs in this process."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from rincode.locator import ranking
from rincode.locator.ranking import MAX_BYTES, Source, included, index_source, rank

QUERY_SHA256 = "9116deb4b3b24346a278373cf1551bd8cee4e0677776105f62b4474ca50dfaba"
FIELDS = ("instance_id", "repo", "base_commit", "problem_statement")


def checksum(file: Path) -> str:
    return hashlib.sha256(file.read_bytes()).hexdigest()


def git(repo: Path, *args: str, stdin: bytes = b"") -> bytes:
    binary = shutil.which("git")
    if binary is None:
        raise RuntimeError("Git is required to read the immutable source trees")
    env = {
        "PATH": os.environ["PATH"],
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    return subprocess.run(
        [binary, "--git-dir", str(repo), *args], check=True, capture_output=True, input=stdin, timeout=150, env=env
    ).stdout


def tree(repo: Path, sha: str) -> dict[str, str]:
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Expected a full Git commit ID")
    listing = git(repo, "ls-tree", "-r", "-z", sha)
    paths = {}
    for item in listing.split(b"\0"):
        if not item:
            continue
        meta, path = item.split(b"\t", 1)
        mode, kind, oid = meta.split()
        name = path.decode("utf-8", errors="surrogateescape")
        if kind == b"blob" and mode in {b"100644", b"100755"} and included(name):
            paths[name] = oid.decode()
    return paths


def index_tree(repo: Path, files: dict[str, str], cache: dict[tuple[str, str], Source | None]) -> list[Source]:
    """Reuse identical path+content pairs. Never carry removed files or old versions into scoring."""
    new = [item for item in files.items() if item not in cache]
    for start in range(0, len(new), 100):
        batch = new[start : start + 100]
        data = git(repo, "cat-file", "--batch", stdin="".join(o + "\n" for _, o in batch).encode())
        stream = io.BytesIO(data)
        for name, oid in batch:
            actual, kind, size = stream.readline().split()
            if actual.decode() != oid or kind != b"blob":
                raise ValueError(f"Missing Git blob {oid}")
            raw = stream.read(int(size))
            if stream.read(1) != b"\n" or len(raw) != int(size):
                raise ValueError("Short Git blob")
            cache[name, oid] = index_source(name, raw) if len(raw) <= MAX_BYTES else None
    # Bound memory by the last version. Snapshot order has no effect on scores.
    indexed = {item: cache[item] for item in files.items()}
    cache.clear()
    cache.update(indexed)
    return [d for d in indexed.values() if d is not None]


def predict(job: tuple[Path, str, list[dict], Path]) -> tuple[str, int]:
    repos, repo, rows, dest = job
    slug = repo.replace("/", "__")
    directory = repos / (slug + ".git")
    cache = {}
    with (dest / (slug + ".jsonl")).open("x", encoding="utf-8") as out:
        for row in rows:
            files = tree(directory, row["base_commit"])
            docs = index_tree(directory, files, cache)
            if not docs:
                raise RuntimeError(f"Empty repository for {row['instance_id']}")
            result = rank(docs, row["problem_statement"], 10, compare=True)
            record = {k: row[k] for k in ("instance_id", "repo", "base_commit")}
            record.update(
                files=len(docs), bm25=result.bm25, bm25_prior=result.bm25_prior, locator=[h.path for h in result.best]
            )
            out.write(json.dumps(record, sort_keys=True) + "\n")
            out.flush()
    return repo, len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("queries", type=Path)
    parser.add_argument("repos", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=3, choices=range(1, 9))
    args = parser.parse_args()
    if checksum(args.queries) != QUERY_SHA256:
        raise ValueError("The 500-question query-only file does not match the frozen input")
    groups = defaultdict(list)
    for line in args.queries.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if set(row) != set(FIELDS):
            raise ValueError("Only issue text, repository, commit and ID are permitted")
        groups[row["repo"]].append(row)
    args.output.mkdir(exist_ok=False)
    plan = {
        "issues": sum(map(len, groups.values())),
        "trees": len({row["base_commit"] for rows in groups.values() for row in rows}),
        "query_sha256": QUERY_SHA256,
        "ranking_sha256": checksum(Path(ranking.__file__)),
        "driver_sha256": checksum(Path(__file__)),
        "primary": "Hit@5, at least one original path in the reference patch, all 500 issues",
        "secondary": ["Hit@1", "Hit@3", "Hit@10", r"no \.py\b in problem_statement (case insensitive)"],
        "baselines": ["BM25 with code tokenization", "same BM25 with identical test and example downweighting"],
    }
    (args.output / "plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    work = [(args.repos, k, v, args.output) for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for repo, size in pool.map(predict, work):
            print(f"{repo}  {size} ranked")
    if checksum(Path(ranking.__file__)) != plan["ranking_sha256"] or checksum(Path(__file__)) != plan["driver_sha256"]:
        raise RuntimeError("Source changed while ranking")
    manifest = {p.name: checksum(p) for p in sorted(args.output.glob("*.jsonl"))}
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
