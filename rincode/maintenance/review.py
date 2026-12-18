"""Reviewable repair workflow shared by the terminal and the desktop project backend."""

from __future__ import annotations

import asyncio
import hashlib
import re
import sqlite3
import tempfile
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rincode.maintenance.gate import evaluate
from rincode.maintenance.handoff import export_bundle
from rincode.maintenance.journal import Journal
from rincode.maintenance.patches import build_patch, replay
from rincode.maintenance.review_inputs import ReviewError, ReviewInputs, confirm_runner, digest, load_inputs

if TYPE_CHECKING:
    from rincode.maintenance.generation import GenerationResult

Record = dict[str, Any]
Generator = Callable[[], Awaitable["GenerationResult"]]
_PRIVATE = {"manifest", "project", "fingerprint", "head", "request_id"}


def _validate_text(text: str, limit: int, name: str) -> str:
    if not isinstance(text, str) or len(text) > limit or not text.replace("\n", " ").isprintable():
        raise ReviewError(f"{name}需为不超过 {limit} 字的文本")
    return text.strip()


def _proposal_digest(record: Record) -> str:
    return digest(
        {
            name: record[name]
            for name in (
                "id",
                "fingerprint",
                "policy_sha256",
                "base_sha256",
                "candidate_sha256",
                "patch_sha256",
                "changed_paths",
            )
        }
    )


def _check_digest(record: Record, expected: str) -> None:
    if (
        not record["digest"]
        or record["digest"] != expected
        or record["digest"] != _proposal_digest(record)
        or hashlib.sha256(record["diff"].encode()).hexdigest() != record["patch_sha256"]
    ):
        raise ReviewError("补丁摘要不匹配，请刷新后重新审阅")


def _current(record: Record) -> ReviewInputs:
    try:
        inputs = load_inputs(Path(record["manifest"]), project=Path(record["project"]))
    except ReviewError:
        raise ReviewError("验收输入已不可用，请重新生成变更") from None
    if inputs.base_sha256 != record["base_sha256"] or inputs.policy_sha256 != record["policy_sha256"]:
        raise ReviewError("基线或验收策略已变化，请重新生成变更")
    return inputs


def _detail(record: Record) -> Record:
    try:
        _current(record)
        stale = False
    except ReviewError:
        stale = True
    public = {key: value for key, value in record.items() if key not in _PRIVATE}
    return {**public, "stale": stale, "audit_sha256": record["head"]}


class ReviewService:
    def __init__(self, project: Path):
        self.journal = Journal(project)

    def get(self, change_id: str) -> Record:
        return _detail(self.journal.get(change_id))

    async def propose(
        self,
        inputs: ReviewInputs,
        *,
        request_id: str,
        instruction: str,
        source: str,
        model: str = "",
        generate: Generator | None = None,
        overlay: dict[str, str] | None = None,
        edit_mode: str = "exact",
    ) -> Record:
        """Idempotent admission. Never repeat a provider request to recover a crashed process."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", request_id):
            raise ReviewError("请求编号需为 1 到 128 位字母、数字或 . _ : -，以字母或数字开头")
        instruction = _validate_text(instruction, 4000, "任务说明")
        model = _validate_text(model, 256, "模型名")
        if not instruction or inputs.task.workspace != self.journal.project:
            raise ReviewError("请提供当前项目的有效任务说明")
        if source not in {"demo", "model", "import"} or (source == "import") != (overlay is not None):
            raise ReviewError("变更来源无效")
        if source != "import" and (generate is None or not model):
            raise ReviewError("请指定模型和生成器")
        if edit_mode not in {"exact", "lines"}:
            raise ReviewError("编辑方式需为 lines 或 exact")
        candidate = inputs.candidate(overlay) if overlay is not None else None
        info = {
            "project": str(self.journal.project),
            "manifest": str(inputs.manifest),
            "instruction": instruction,
            "source": source,
            "model": model,
            "request_id": request_id,
            "edit_mode": edit_mode if source != "import" else "",
            "base_sha256": inputs.base_sha256,
            "policy_sha256": inputs.policy_sha256,
            "command": list(inputs.task.command),
            "timeout_seconds": inputs.task.timeout_seconds,
            "failure_exit_code": inputs.failure_exit_code,
            "failure_marker": inputs.failure_marker,
            "success_marker": inputs.success_marker,
        }
        if inputs.vm_image:
            info["vm_image"] = inputs.vm_image
        if inputs.verification_runs > 1:
            info["verification_runs"] = inputs.verification_runs
        fingerprint = digest({"request": info, "overlay": overlay})
        change_id = uuid.uuid4().hex
        calls = attempts = 0 if source == "import" else None
        initial = {
            **info,
            "fingerprint": fingerprint,
            "id": change_id,
            "digest": "",
            "changed_paths": [],
            "checks": None,
            "tool_calls": calls,
            "provider_calls": attempts,
            "candidate_sha256": "",
            "patch_sha256": "",
            "diff": "",
        }
        with self.journal.reserve(initial) as (record, fresh):
            if not fresh:
                return {**_detail(record), "replayed": True}
            try:
                if candidate is None and generate is not None:
                    generated = await generate()
                    calls = generated.tool_calls
                    attempts = generated.provider_calls
                    candidate = inputs.candidate(generated.changes)
                if candidate is None:
                    raise ReviewError("缺少候选改动")
                artifact = build_patch(inputs, candidate)
                fields = {
                    **artifact,
                    "digest": _proposal_digest({**record, **artifact}),
                    "tool_calls": calls,
                    "provider_calls": attempts,
                }
            except (KeyboardInterrupt, asyncio.CancelledError):
                self.journal.advance(record, "interrupted", "generation_cancelled")
                raise
            except Exception as exc:
                message = "生成失败，未提交补丁"
                reason = "generation_failed"
                if source != "import":
                    from rincode.maintenance.generation import GenerationError

                    if isinstance(exc, GenerationError):
                        message = str(exc)
                        reason = exc.reason
                        attempts, calls = exc.provider_calls, exc.tool_calls
                self.journal.advance(record, "failed", reason, fields={"tool_calls": calls, "provider_calls": attempts})
                if isinstance(exc, ReviewError):
                    raise
                raise ReviewError(f"{message}。变更编号 {change_id}") from None
            completed = self.journal.advance(record, "pending", "patch_ready", fields=fields)
            return {**_detail(completed), "replayed": False}

    def verify(self, change_id: str, expected: str, *, trust_local: bool = False, vm_image: str = "") -> Record:
        with self.journal.owner(change_id):
            current = self.journal.get(change_id)
            _check_digest(current, expected)
            if current["state"] != "pending":
                raise ReviewError("只有待验收变更可以执行验收，不会自动重试")
            inputs = _current(current)
            confirm_runner(inputs.vm_image, trust_local=trust_local, vm_image=vm_image)
            running = self.journal.advance(current, "verifying", "verification_started")
            try:
                evidence = evaluate(inputs, current["diff"], current["candidate_sha256"])
            except (KeyboardInterrupt, asyncio.CancelledError):
                self.journal.advance(running, "interrupted", "verification_cancelled")
                raise
            except ReviewError:
                self.journal.advance(running, "failed", "verification_setup_failed")
                raise
            except (OSError, ValueError, RuntimeError):
                self.journal.advance(running, "failed", "verification_setup_failed")
                raise ReviewError("验收环境或补丁回放失败，请检查运行条件") from None
            result = self.journal.advance(
                running,
                evidence["state"],
                evidence["reason"],
                fields={k: v for k, v in evidence.items() if k not in {"state", "reason"}},
            )
            return _detail(result)

    def decide(self, change_id: str, expected: str, decision: str, note: str = "") -> Record:
        current = self.journal.get(change_id)
        _check_digest(current, expected)
        note = _validate_text(note, 500, "审阅备注")
        if decision == "approve":
            if current["state"] != "verified":
                raise ReviewError("只有验收通过且尚未审阅的变更可以批准")
            _current(current)
            state = "approved"
        elif decision == "reject" and current["state"] in {"pending", "verified"}:
            state = "rejected"
        else:
            raise ReviewError("当前状态不允许该审阅决定")
        return _detail(self.journal.advance(current, state, f"review_{state}", note=note))

    def export(self, change_id: str, expected: str) -> Record:
        """Publish a patch and its pinned verification receipt outside the original project."""
        with self.journal.owner(change_id):
            current = self.journal.get(change_id)
            _check_digest(current, expected)
            if current["state"] != "approved":
                raise ReviewError("导出前需要通过验收和人工审阅")
            inputs = _current(current)
            with tempfile.TemporaryDirectory(prefix="rincode-check-patch-") as temp:
                replay(Path(temp) / "project", inputs, current["diff"], current["candidate_sha256"])
            _current(current)
            bundle = export_bundle(self.journal.directory / "exports", inputs, current)
            if current["reason"] != "patch_exported":
                self.journal.advance(current, "approved", "patch_exported")
            return bundle


STORAGE_ERRORS = (OSError, sqlite3.Error)
