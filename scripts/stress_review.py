"""Cold-start, cross-process idempotency and conflicting decision exercise.

The workers use real OS locks, SQLite, Git and a tiny local verifier. The model
is a deterministic stub. Nothing in this exercise measures model quality or
production throughput. Every trial gets a different state directory.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import multiprocessing as mp
import os
import sqlite3
import sys
import tempfile
import traceback
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import monotonic_ns
from types import SimpleNamespace

from rincode.maintenance.journal import BusyReviewError
from rincode.maintenance.review import ReviewService
from rincode.maintenance.review_inputs import ReviewError, load_inputs

_barrier = None


def _initialize(barrier):
    global _barrier
    _barrier = barrier


def _worker(folder: str, action: str, target: tuple[str, str] | None) -> tuple[str, str, int, int]:
    root = Path(folder)
    os.environ["RINCODE_HOME"] = str(root / "state")
    _barrier.wait(timeout=30)
    started = monotonic_ns()
    attempts = 0

    async def generate():
        nonlocal attempts
        attempts += 1
        # Keep the owner live while other processes read the same request.
        await asyncio.sleep(0.05)
        return SimpleNamespace(changes={"source.txt": "new"}, tool_calls=0, provider_calls=1)

    try:
        service = ReviewService(root / "checkout")
        if action == "submit":
            result = asyncio.run(
                service.propose(
                    load_inputs(root / "task.json"),
                    request_id="one-key",
                    instruction="replace the old value",
                    source="model",
                    model="stub/no-network",
                    generate=generate,
                )
            )
            response = "replay" if result["replayed"] else "owner"
        elif action == "verify":
            if target is None:
                raise ValueError("missing verification target")
            try:
                result = service.verify(*target, trust_local=True)
                response = "verifier" if result["state"] == "verified" else result["state"]
            except BusyReviewError:
                result = service.get(target[0])
                response = "verify_conflict"
            except ReviewError:
                result = service.get(target[0])
                if result["state"] != "verified":
                    raise
                response = "verify_conflict"
        else:
            if target is None:
                raise ValueError("missing decision target")
            try:
                result = service.decide(*target, action)
                response = "decision"
            except ReviewError:
                result = service.get(target[0])
                if result["state"] not in {"approved", "rejected"}:
                    raise
                response = "conflict"
        return response, result["id"], attempts, monotonic_ns() - started
    except sqlite3.Error as exc:
        last = traceback.extract_tb(exc.__traceback__)[-1]
        kind = getattr(exc, "sqlite_errorname", type(exc).__name__)
        return f"{kind}@{last.name}:{last.lineno}", "", attempts, monotonic_ns() - started
    except Exception as exc:
        return type(exc).__name__, "", attempts, monotonic_ns() - started


def _prepare(root: Path, verification_runs: int) -> None:
    checkout = root / "checkout"
    checkout.mkdir(parents=True)
    (checkout / "source.txt").write_bytes(b"old")
    (checkout / "verify.py").write_text(
        "from pathlib import Path\n"
        "new = Path('source.txt').read_bytes() == b'new'\n"
        # Test-only counter outside the snapshots. Count real commands, not journal events.
        f"with Path({str(root / 'observed')!r}).open('ab') as out: out.write(b'N' if new else b'O')\n"
        "if not new: raise SystemExit('old value')\n"
        "print('new value')\n",
        encoding="utf-8",
    )
    manifest = {
        "workspace": "checkout",
        "files": ["source.txt", "verify.py"],
        "allowed_paths": ["source.txt"],
        "protected_paths": ["verify.py"],
        "command": ["@python", "-I", "-B", "verify.py"],
        "failure_marker": "old value",
        "success_marker": "new value",
        "verification_runs": verification_runs,
    }
    (root / "task.json").write_text(json.dumps(manifest), encoding="utf-8")


def exercise(workers: int, rounds: int, verification_runs: int = 1) -> dict:
    """Return aggregate counts. No prompts, project paths or diffs in the report."""
    if not 2 <= workers <= 16 or not 1 <= rounds <= 100:
        raise ValueError("use 2-16 workers, 1-100 rounds")
    if not 1 <= verification_runs <= 5:
        raise ValueError("use 1-5 verification runs")
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(workers)
    counts: Counter[str] = Counter()
    latencies = []
    bad_rounds = []
    original = os.environ.get("RINCODE_HOME")
    try:
        with (
            tempfile.TemporaryDirectory(prefix="rincode-race-") as temp,
            ProcessPoolExecutor(
                max_workers=workers, mp_context=ctx, initializer=_initialize, initargs=(barrier,)
            ) as pool,
        ):
            for index in range(rounds):
                root = Path(temp) / str(index)
                os.environ["RINCODE_HOME"] = str(root / "state")
                _prepare(root, verification_runs)
                submissions = [pool.submit(_worker, str(root), "submit", None) for _ in range(workers)]
                results = [future.result(timeout=60) for future in submissions]
                phases = Counter(result[0] for result in results)
                counts.update(phases)
                ids = {result[1] for result in results}
                attempts = sum(result[2] for result in results)
                counts["stub_calls"] += attempts
                latencies.extend(result[3] for result in results)
                if attempts != 1 or len(ids) != 1 or phases != {"owner": 1, "replay": workers - 1}:
                    bad_rounds.append(index + 1)
                    continue
                service = ReviewService(root / "checkout")
                record = service.get(ids.pop())
                target = (record["id"], record["digest"])
                verifications = [pool.submit(_worker, str(root), "verify", target) for _ in range(workers)]
                checks = Counter(future.result(timeout=90)[0] for future in verifications)
                counts.update(checks)
                trace = root / "observed"
                commands = trace.read_bytes() if trace.exists() else b""
                counts["test_commands"] += len(commands)
                if (
                    service.journal.page()["total"] != 1
                    or checks != {"verifier": 1, "verify_conflict": workers - 1}
                    or commands != b"ON" * verification_runs
                    or service.get(target[0])["state"] != "verified"
                ):
                    bad_rounds.append(index + 1)
                    continue
                decisions = [
                    pool.submit(_worker, str(root), "approve" if i % 2 else "reject", target) for i in range(workers)
                ]
                outcomes = Counter(future.result(timeout=60)[0] for future in decisions)
                counts.update(outcomes)
                final = service.get(target[0])
                counts[final["state"]] += 1
                if (
                    outcomes != {"decision": 1, "conflict": workers - 1}
                    or len(final["events"]) != 5
                    or final["state"] not in {"approved", "rejected"}
                    or (root / "checkout/source.txt").read_bytes() != b"old"
                ):
                    bad_rounds.append(index + 1)
    finally:
        if original is None:
            os.environ.pop("RINCODE_HOME", None)
        else:
            os.environ["RINCODE_HOME"] = original
    timings = sorted(latencies)
    return {
        "schema": "rincode.review-stress.v1",
        "model": "stub/no-network",
        "workers": workers,
        "rounds": rounds,
        "verification_runs": verification_runs,
        "counts": dict(counts),
        "failed_rounds": bad_rounds,
        "submission_ms": {f"p{p}": round(timings[(p * len(timings) - 1) // 100] / 1e6, 3) for p in (50, 95, 99)},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--verification-runs", type=int, default=1)
    args = parser.parse_args()
    try:
        report = exercise(args.workers, args.rounds, args.verification_runs)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, sort_keys=True))
    return int(bool(report["failed_rounds"]))


if __name__ == "__main__":
    sys.exit(main())
