"""Replay deterministic runtime faults against an actual RinCode checkout.

This measures harness invariants with a controlled provider, not LLM task quality.
Each checkout is imported in a separate process to avoid editable-install leakage.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


async def _probe(source_root: Path) -> dict:
    sys.path.insert(0, str(source_root))
    from loguru import logger

    logger.remove()
    import rincode
    from rincode.agent.loop import AgentLoop
    from rincode.agent.tools.filesystem import WriteFileTool
    from rincode.providers.base import GenerationSettings, LLMProvider, LLMResponse, ToolCallRequest
    from rincode.spine import ChatType, Origin, Source, TurnRequest
    from rincode.utils.helpers import estimate_prompt_tokens

    if not Path(rincode.__file__).resolve().is_relative_to(source_root):
        raise RuntimeError("runtime import escaped requested source root")

    class Provider(LLMProvider):
        def __init__(self):
            super().__init__(api_key="offline")
            self.generation = GenerationSettings(max_tokens=128)
            self.requests = []
            self.repeat = False

        def get_default_model(self):
            return "offline/replay"

        async def chat(self, messages, tools=None, model=None, **kwargs):
            self.requests.append(
                {
                    "estimated_prompt_tokens": estimate_prompt_tokens(messages, tools),
                    "reserved_output": kwargs.get("max_tokens"),
                    "messages": len(messages),
                }
            )
            if self.repeat and tools:
                return LLMResponse(
                    content=None, tool_calls=[ToolCallRequest(id="list", name="list_dir", arguments={"path": "."})]
                )
            return LLMResponse(content="Partial result." if self.repeat else "done")

    checks = []
    with tempfile.TemporaryDirectory(prefix="rincode-contract-replay-") as temp:
        root = Path(temp)
        provider = Provider()
        workspace = root / "deny"
        workspace.mkdir()
        loop = AgentLoop(provider, workspace, disabled_tools=["write_file"])
        target = workspace / "must-not-exist.txt"
        loop.tools.unregister("write_file")
        loop.tools.register(WriteFileTool(workspace=workspace))
        result = await loop.tools.execute("write_file", {"path": str(target), "content": "unauthorized"})
        checks.append(
            {
                "id": "dynamic_registration_preserves_deny",
                "passed": not target.exists() and loop.tools.get("write_file") is None,
                "side_effect_observed": target.exists(),
                "result": str(result)[:180],
            }
        )
        await loop.close()

        workspace = root / "budget"
        workspace.mkdir()
        provider = Provider()
        loop = AgentLoop(provider, workspace, context_window_tokens=4096)
        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "history " * 8000},
            {"role": "assistant", "content": "old answer"},
            {"role": "user", "content": "Current task."},
        ]
        await loop._run_agent_loop(messages)
        checks.append(
            {
                "id": "actual_request_fits_estimated_budget",
                "passed": bool(provider.requests)
                and all(r["estimated_prompt_tokens"] + 128 <= 4096 for r in provider.requests),
                "context_window": 4096,
                "requests": provider.requests,
            }
        )
        await loop.close()

        workspace = root / "exhaustion"
        workspace.mkdir()
        provider = Provider()
        provider.repeat = True
        loop = AgentLoop(provider, workspace, max_iterations=1)

        async def noop(*args, **kwargs):
            pass

        loop._start_executor = noop
        loop._connect_mcp = noop
        req = TurnRequest(
            origin=Origin.USER,
            source=Source(channel="cli", chat_id="replay", sender_id="user", chat_type=ChatType.DM),
            text="Inspect current files.",
        )
        outcome = await loop.run_turn(req, noop, lambda: [], stream=False)
        status = getattr(outcome, "status", "completed")
        checks.append(
            {
                "id": "exhaustion_is_not_completed",
                "passed": status == "exhausted",
                "status": status,
                "stop_reason": getattr(outcome, "stop_reason", None),
            }
        )
        await loop.close()

        workspace = root / "close"
        workspace.mkdir()
        loop = AgentLoop(Provider(), workspace)
        started = asyncio.Event()
        cleaned = asyncio.Event()

        async def blocked(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()

        loop.subagents._run_subagent_inner = blocked
        await loop.subagents.spawn("Inspect files", session_key="cli:replay")
        await asyncio.wait_for(started.wait(), 5)
        await loop.close()
        remaining = [t for t in loop.subagents._running_tasks.values() if not t.done()]
        checks.append(
            {
                "id": "runtime_close_drains_children",
                "passed": not remaining and cleaned.is_set(),
                "remaining_tasks": len(remaining),
                "cleanup_observed": cleaned.is_set(),
            }
        )
        # Cleanup for old runtimes is intentionally after observing their result.
        for task in remaining:
            task.cancel()
        if remaining:
            await asyncio.gather(*remaining, return_exceptions=True)

    return {
        "schema": "rincode.runtime-contract-replay.v1",
        "kind": "deterministic_controlled_provider",
        "provider_calls_paid": 0,
        "source_root": str(source_root),
        "imported_from": str(Path(rincode.__file__).resolve()),
        "checks": checks,
        "passed": sum(c["passed"] for c in checks),
        "total": len(checks),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    source = args.source_root.resolve()
    if args.worker:
        print(json.dumps(asyncio.run(_probe(source)), ensure_ascii=False))
        return 0
    if args.output is None:
        parser.error("--output is required")
    if args.output.exists():
        parser.error("output already exists; preserve previous evidence")
    process = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--worker", "--source-root", str(source)],
        cwd=source,
        env={**os.environ, "PYTHONPATH": str(source)},
        capture_output=True,
        text=True,
        timeout=45,
        check=True,
    )
    report = json.loads(process.stdout)
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git is required to identify the runtime checkout")
    report["git_commit"] = subprocess.run(
        [git, "rev-parse", "HEAD"], cwd=source, capture_output=True, text=True, check=True
    ).stdout.strip()
    report["probe_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    report["runtime_files_sha256"] = {
        str(path.relative_to(source)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted((source / "rincode").rglob("*.py"))
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"passed": report["passed"], "total": report["total"], "output": str(args.output.resolve())}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
