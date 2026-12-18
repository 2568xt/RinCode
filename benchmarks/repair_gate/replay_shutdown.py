"""Replay a trusted Feishu shutdown comparison with the RinCode Python package and lark-oapi installed."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

from rincode.maintenance.gate import check_patch
from rincode.maintenance.patches import build_patch, import_patch, replay
from rincode.maintenance.review_inputs import load_inputs

HERE = Path(__file__).resolve().parent


def diagnose(inputs, kind, context):
    # This readout is kept separate from the gate, which deliberately discards raw logs.
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "project"
        if kind == "base":
            root = HERE / "project"
        else:
            overlay, _ = import_patch(inputs, HERE / f"{kind}.patch")
            item = build_patch(inputs, inputs.candidate(overlay))
            replay(root, inputs, item["diff"], item["candidate_sha256"])
        if hashlib.sha256((root / context["module"]).read_bytes()).hexdigest() != context["source_sha256"][kind]:
            raise RuntimeError(f"Unexpected source for {kind}")
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "probe.py", "observe"],
            cwd=root,
            capture_output=True,
            timeout=30,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trust-local", action="store_true", required=True, help="确认这份本地代码和测试可信")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    context = json.loads((HERE / "context.json").read_bytes())
    for name, digest in context["files"].items():
        if hashlib.sha256((HERE / name).read_bytes()).hexdigest() != digest:
            raise RuntimeError(f"Unexpected input {name}")
    inputs = load_inputs(HERE / "cleanup.json")
    observations = {}
    expected = {
        "base": ("Event loop is closed", "CORO_CREATED"),
        "archived": (None, "CORO_CREATED"),
        "working": (None, "CORO_CLOSED"),
    }
    for kind, (exc, state) in expected.items():
        record = diagnose(inputs, kind, context)
        if record != {"exception": exc, "coroutine": state}:
            raise RuntimeError(f"Unexpected diagnostic for {kind}: {record}")
        observations[kind] = record
        if not args.json:
            label = {"base": "原版", "archived": "Qwen3 4B 留存改动", "working": "工作区修正"}[kind]
            print(
                label,
                "抛出异常" if exc else "没有抛出异常",
                "协程已关闭" if state == "CORO_CLOSED" else "协程未关闭",
                flush=True,
            )

    reports = []
    for criterion in ("exception", "cleanup"):
        for kind in ("archived", "working"):
            result = check_patch(HERE / f"{criterion}.json", HERE / f"{kind}.patch", trust_local=args.trust_local)
            failed = (criterion, kind) == ("cleanup", "archived")
            if (
                result["input_patch_sha256"] != context["patch_sha256"][kind]
                or result["reproduced"] != 3
                or result["passed"] != (0 if failed else 3)
                or result["state"] != ("failed" if failed else "verified")
            ):
                raise RuntimeError(f"Unexpected {criterion}/{kind} result: {result['reason']}")
            reports.append(dict(criterion=criterion, kind=kind, **result))
            if not args.json:
                scope = "只检查未报错" if criterion == "exception" else "再检查协程是否关闭"
                change = "Qwen3 4B" if kind == "archived" else "工作区修正"
                print(f"{scope}　{change}　旧版复现 3/3　新版通过 {result['passed']}/3", flush=True)
    if args.json:
        payload = dict(
            python=platform.python_version(),
            sdk=importlib.metadata.version("lark-oapi"),
            diagnostic=observations,
            records=reports,
        )
        print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
