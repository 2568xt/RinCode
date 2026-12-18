"""Fetch only public issue data and historical Git objects into a new data directory."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path

from benchmarks.locator.predict import FIELDS, QUERY_SHA256, checksum

REVISION = "c104f840cc67f8b6eec6f759ebc8b2693d585d4a"
RECORDS_SHA256 = "e1b70254514c107a92a37514ee94faae646baed60f97bd535097bb910d042df5"
URL = (
    "https://datasets-server.huggingface.co/rows?"
    "dataset=princeton-nlp%2FSWE-bench_Verified&config=default&split=test&offset={}&length=100"
)


def encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def pages(directory: Path) -> list[dict]:
    rows = []
    for offset in range(0, 500, 100):
        page = directory / (f"rows{offset}.json" if offset else "first.json")
        records = json.loads(page.read_bytes())["rows"]
        if any(r["truncated_cells"] for r in records):
            raise ValueError("Truncated input data")
        rows.extend(r["row"] for r in records)
    if hashlib.sha256(encode(rows).encode()).hexdigest() != RECORDS_SHA256:
        raise ValueError(f"Rows differ from the verified dataset snapshot at revision {REVISION}")
    return rows


def queries(rows: list[dict], dest: Path) -> None:
    with dest.open("x", encoding="utf-8", newline="\n") as out:
        for row in rows:
            out.write(encode({k: row[k] for k in FIELDS}) + "\n")
    if checksum(dest) != QUERY_SHA256:
        raise ValueError("Unexpected query data")


def fetch(directory: Path) -> None:
    curl, git = shutil.which("curl"), shutil.which("git")
    if not curl or not git:
        raise RuntimeError("curl and Git are required for public data preparation")
    directory.mkdir(exist_ok=False)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(directory.resolve()),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    for offset in range(0, 500, 100):
        path = directory / (f"rows{offset}.json" if offset else "first.json")
        subprocess.run(
            [
                curl,
                "-q",
                "--fail",
                "--silent",
                "--show-error",
                "--location",
                "--proto",
                "=https",
                "--retry",
                "2",
                "--max-time",
                "90",
                "-o",
                str(path),
                URL.format(offset),
            ],
            env=env,
            check=True,
        )
    rows = pages(directory)
    queries(rows, directory / "queries.jsonl")
    commits = defaultdict(set)
    for row in rows:
        commits[row["repo"]].add(row["base_commit"])
    for repo, shas in sorted(commits.items()):
        target = directory / "repos" / (repo.replace("/", "__") + ".git")
        target.parent.mkdir(exist_ok=True)
        subprocess.run([git, "init", "-q", "--bare", str(target)], check=True, env=env)
        subprocess.run(
            [
                git,
                "-c",
                "credential.helper=",
                "--git-dir",
                str(target),
                "fetch",
                "-q",
                "--depth=1",
                "--no-tags",
                "--no-auto-maintenance",
                "--no-recurse-submodules",
                f"https://github.com/{repo}.git",
                *sorted(shas),
            ],
            env=env,
            check=True,
            timeout=900,
        )
        print(repo, len(shas))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    fetch(parser.parse_args().destination)
