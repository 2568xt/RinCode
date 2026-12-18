"""Portable patch receipts, pinned by the consumer and independently replayed.

The receipt never supplies a command or a path to the verifier. Its hash must
come from a trusted review channel. An unkeyed digest does not prove identity.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from rincode.maintenance.gate import evaluate
from rincode.maintenance.patches import replay
from rincode.maintenance.review_inputs import (
    MAX_DIFF,
    ReviewError,
    ReviewInputs,
    canonical,
    confirm_runner,
    load_inputs,
)

_Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["rincode.review.v1"] = "rincode.review.v1"
    change_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    approval_sha256: _Hash
    contract_sha256: _Hash
    base_sha256: _Hash
    candidate_sha256: _Hash
    patch_sha256: _Hash
    changed_paths: list[str] = Field(min_length=1, max_length=16)


def _read(path: Path, size: int) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > size:
        raise ReviewError("交付文件无效，需使用未经修改的普通文件")
    with path.open("rb") as stream:
        data = stream.read(size + 1)
    if len(data) > size:
        raise ReviewError("交付文件超过上限")
    return data


def _publish(directory: Path, path: Path, content: bytes) -> None:
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        staging = Path(temp) / "artifact"
        with staging.open("xb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(staging, path)
        except FileExistsError:
            if (
                path.is_symlink()
                or not path.is_file()
                or path.stat().st_size != len(content)
                or _read(path, len(content)) != content
            ):
                raise ReviewError("导出目标已有其他内容，已保留原文件") from None


def export_bundle(directory: Path, inputs: ReviewInputs, current: dict[str, Any]) -> dict[str, str]:
    if directory.is_symlink():
        raise ReviewError("导出目录不能是链接")
    directory.mkdir(mode=0o700, exist_ok=True)
    receipt = _Receipt(
        change_id=current["id"],
        approval_sha256=current["approval_sha256"],
        contract_sha256=inputs.contract_sha256,
        base_sha256=current["base_sha256"],
        candidate_sha256=current["candidate_sha256"],
        patch_sha256=current["patch_sha256"],
        changed_paths=current["changed_paths"],
    )
    patch = directory / f"{receipt.change_id}-{receipt.patch_sha256[:12]}.patch"
    metadata = patch.with_suffix(".review.json")
    payload = (canonical(receipt.model_dump()) + "\n").encode()
    # Link each complete file without replacement. The receipt is published last.
    # If interrupted between them a retry accepts only byte-identical files.
    _publish(directory, patch, current["diff"].encode())
    _publish(directory, metadata, payload)
    return {
        "path": str(patch),
        "sha256": receipt.patch_sha256,
        "receipt_path": str(metadata),
        "receipt_sha256": hashlib.sha256(payload).hexdigest(),
    }


def recheck(
    manifest: Path, patch: Path, receipt_sha256: str, *, trust_local: bool = False, vm_image: str = ""
) -> dict[str, Any]:
    """Re-run checks on a different checkout without access to the reviewer's database."""
    inputs = load_inputs(manifest)
    confirm_runner(inputs.vm_image, trust_local=trust_local, vm_image=vm_image)
    payload = _read(patch.with_suffix(".review.json"), 16 * 1024)
    if hashlib.sha256(payload).hexdigest() != receipt_sha256:
        raise ReviewError("回执与指定摘要不符")
    try:
        receipt = _Receipt.model_validate_json(payload)
        if (canonical(receipt.model_dump()) + "\n").encode() != payload:
            raise ReviewError("回执格式与导出内容不一致")
    except ValidationError:
        raise ReviewError("回执格式无效") from None
    if inputs.contract_sha256 != receipt.contract_sha256 or inputs.base_sha256 != receipt.base_sha256:
        raise ReviewError("本机验收清单或基线与批准版本不一致")
    data = _read(patch, MAX_DIFF)
    if hashlib.sha256(data).hexdigest() != receipt.patch_sha256:
        raise ReviewError("补丁与批准版本不一致")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ReviewError("补丁不是 UTF-8 文本") from None
    with tempfile.TemporaryDirectory(prefix="rincode-recheck-") as temp:
        actual = replay(Path(temp) / "project", inputs, text, receipt.candidate_sha256)
        if actual != receipt.changed_paths:
            raise ReviewError("补丁文件列表与回执不一致")
    evidence = evaluate(inputs, text, receipt.candidate_sha256)
    return {
        "id": receipt.change_id,
        **evidence,
        "patch_sha256": receipt.patch_sha256,
        "receipt_sha256": receipt_sha256,
        "vm_image": inputs.vm_image,
    }
