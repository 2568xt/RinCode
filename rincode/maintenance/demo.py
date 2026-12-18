"""Offline, executable example of an event deduplication bug across two workspaces."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from rincode.maintenance.review import ReviewService
from rincode.maintenance.review_inputs import (
    GUEST_PYTHON,
    ReviewError,
    load_inputs,
    python_executable,
    validate_vm_image,
)

_ORIGINAL = '''"""Record webhook deliveries once per workspace, without dropping another team's event."""


class Inbox:
    def __init__(self):
        self.seen = set()
        self.events = []

    def receive(self, workspace, delivery_id, payload):
        key = delivery_id
        if key in self.seen:
            return False
        self.seen.add(key)
        self.events.append((workspace, payload))
        return True
'''
_CHECK = """import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from inbox import Inbox


def require(ok, reason):
    if not ok:
        sys.exit(reason)


inbox = Inbox()
require(inbox.receive("support", "evt-42", "first"), "first delivery lost")
require(not inbox.receive("support", "evt-42", "retry"), "duplicate accepted")
require(inbox.receive("billing", "evt-42", "next"), "cross-workspace delivery lost")
require(not inbox.receive("billing", "evt-42", "retry"), "second duplicate accepted")
require(inbox.receive("support", "evt-43", "third"), "next delivery lost")
require(inbox.events == [("support", "first"), ("billing", "next"), ("support", "third")], "unexpected events")
print("6 delivery checks passed")
"""


async def demo(directory: Path, *, vm_image: str = "") -> dict[str, Any]:
    from rincode.maintenance.generation import ScriptedRepairProvider, generate_changes

    if vm_image:
        validate_vm_image(vm_image)
    directory = directory.expanduser().absolute()
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    except FileExistsError:
        raise ReviewError("演示需要一个尚不存在的新目录，不会覆盖原文件") from None
    project = directory.resolve() / "project"
    (project / "checks").mkdir(parents=True)
    (project / "inbox.py").write_bytes(_ORIGINAL.encode())
    (project / "checks/run.py").write_bytes(_CHECK.encode())
    manifest = directory / "task.json"
    manifest.write_text(
        json.dumps(
            {
                "workspace": "project",
                "files": ["inbox.py", "checks/run.py"],
                "allowed_paths": ["inbox.py"],
                "protected_paths": ["checks/"],
                "command": ["@python", "-I", "-B", "checks/run.py"],
                "failure_exit_code": 1,
                "failure_marker": "cross-workspace delivery lost",
                "success_marker": "6 delivery checks passed",
                "timeout_seconds": 10,
                **({"vm_image": vm_image} if vm_image else {}),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    inputs = load_inputs(manifest)
    instruction = "修复 Webhook 跨团队误去重。同一团队重复投递只处理一次，不同团队的同编号事件都要保留。"
    provider = ScriptedRepairProvider("inbox.py", "key = delivery_id", "key = (workspace, delivery_id)")
    model = provider.get_default_model()

    async def generate():
        return await generate_changes(
            provider=provider,
            model=model,
            instruction=instruction,
            files={name: inputs.files[name].decode() for name in inputs.visible},
            writable=inputs.writable,
        )

    service = ReviewService(project)
    pending = await service.propose(
        inputs,
        request_id="demo-delivery-42",
        instruction=instruction,
        model=model,
        source="demo",
        generate=generate,
    )
    # Only the bundled example is eligible for this shortcut. Recheck the entire input
    # including the actual interpreter before invoking the fixture. No custom manifests.
    if (
        inputs.files != {"inbox.py": _ORIGINAL.encode(), "checks/run.py": _CHECK.encode()}
        or inputs.vm_image != vm_image
        or inputs.task.command != (GUEST_PYTHON if vm_image else python_executable(), "-I", "-B", "checks/run.py")
        or inputs.task.workspace != project
    ):
        raise ReviewError("演示项目与内置样例不一致")
    verified = await asyncio.to_thread(
        service.verify, pending["id"], pending["digest"], trust_local=not vm_image, vm_image=vm_image
    )
    return {**verified, "project": str(project), "manifest": str(manifest), "offline": not vm_image}
