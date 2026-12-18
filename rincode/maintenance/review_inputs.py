"""Bounded inputs for reviewable repairs. A manifest selects files, never a whole checkout."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from rincode.maintenance.acceptance import MaintenanceTask, _matches_any, _snapshot_digest

MAX_FILE = 256 * 1024
MAX_TOTAL = 8 * 1024 * 1024
MAX_DIFF = 192 * 1024
GUEST_PYTHON = "/usr/local/bin/python3"
_VM_IMAGE = re.compile(r"docker\.io/library/python@sha256:[0-9a-f]{64}")
_EXCLUDED = {
    ".git",
    ".rincode",
    ".ssh",
    ".aws",
    ".venv",
    "node_modules",
    ".netrc",
    ".npmrc",
    ".gitattributes",
    ".pytest_cache",
    "__pycache__",
}
_SENSITIVE = (".pem", ".pfx", ".p12", ".key", ".env", ".keystore")
_BIDI = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


class ReviewError(ValueError):
    """A public reason. Do not include tool output, raw arguments or file contents."""


def validate_vm_image(image: str) -> None:
    if not _VM_IMAGE.fullmatch(image):
        raise ReviewError("虚拟机需要按平台固定摘要的 docker.io/library/python@sha256 镜像")


def confirm_runner(image: str, *, trust_local: bool, vm_image: str) -> None:
    """The operator must independently select the execution environment."""
    if image:
        validate_vm_image(image)
        if trust_local or vm_image != image:
            raise ReviewError("请核对并使用与清单完全相同的 --vm-image，虚拟机验收禁止切换成本机执行")
    elif vm_image or trust_local is not True:
        raise ReviewError("本机验收会执行代码，请先核对命令和补丁，可信时单独使用 --trust-local")


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _path(value: str, *, rule: bool = False) -> str:
    relative = value.removesuffix("/") if rule else value
    parts = PurePosixPath(relative).parts
    if (
        not parts
        or relative != "/".join(parts)
        or PurePosixPath(relative).is_absolute()
        or len(relative.encode()) > 240
        or any(
            part == ".."
            or part != part.strip()
            or part.endswith(".")
            or part.lower() in _EXCLUDED
            or part.lower().startswith(".env")
            or part.lower().endswith(_SENSITIVE)
            or not re.fullmatch(r"[\w. @+-]+", part)
            for part in parts
        )
    ):
        raise ReviewError("文件清单包含不支持的路径或敏感文件名")
    return value


def _text(data: bytes) -> str:
    if len(data) > MAX_FILE:
        raise ReviewError("单文件超过 256 KiB 上限")
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        raise ReviewError("只支持 UTF-8 文本文件") from None
    if any(c in text for c in _BIDI) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
        raise ReviewError("文件包含不可审阅的控制字符")
    return text


def python_executable() -> str:
    """Normalize python/python3 aliases in one environment without resolving out of a venv."""
    executable = Path(sys.executable)
    alias = executable.with_name("python.exe" if os.name == "nt" else "python")
    return str(alias) if alias.is_file() and alias.samefile(executable) else str(executable)


def _disk_path(path: Path) -> Path:
    root = path.resolve(strict=True)
    # APFS allows opening 'project' as 'PROJECT', but hashes those spellings differently.
    if sys.platform == "darwin":
        import fcntl

        fd = os.open(root, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            actual = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
            root = Path(os.fsdecode(actual.split(b"\0", 1)[0]))
        finally:
            os.close(fd)
    return root


def project_root(path: Path) -> Path:
    root = _disk_path(path)
    if not root.is_dir() or root.parent == root:
        raise ReviewError("清单项目无效")
    return root


def _read(root: Path, name: str, entries: dict[tuple[str, ...], set[str]] | None = None) -> bytes:
    """Walk each component without following a link, including during replacement on POSIX."""
    parts = name.split("/")
    entries = {} if entries is None else entries

    def check_spelling(parent: Path | int, index: int) -> None:
        prefix = tuple(parts[:index])
        if prefix not in entries:
            entries[prefix] = set(os.listdir(parent))
        if parts[index] not in entries[prefix]:
            raise ReviewError("文件路径与磁盘拼写不一致或文件不存在")

    if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for index, part in enumerate(parts[:-1]):
                check_spelling(directory, index)
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory)
                directory = child
            check_spelling(directory, len(parts) - 1)
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        finally:
            os.close(directory)
    else:
        target = root
        for index, part in enumerate(parts):
            check_spelling(target, index)
            target /= part
            if target.is_symlink() or target.is_junction():
                raise ReviewError("清单中不允许链接")
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ReviewError("只能读取普通文件")
        data = handle.read(MAX_FILE + 1)
    _text(data)
    return data


def read_files(root: Path, names: list[str]) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    entries: dict[tuple[str, ...], set[str]] = {}
    total = 0
    for name in sorted(names):
        data = _read(root, name, entries)
        total += len(data)
        if total > MAX_TOTAL:
            raise ReviewError("验收输入总量超过 8 MiB 上限")
        files[name] = data
    return files


class _Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    workspace: str = Field(min_length=1)
    command: list[str] = Field(min_length=1, max_length=64)
    allowed_paths: list[str] = Field(min_length=1, max_length=256)
    protected_paths: list[str] = Field(min_length=1, max_length=256)
    files: list[str] = Field(min_length=2, max_length=256)
    context_paths: list[str] = Field(default_factory=list, max_length=256)
    timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    failure_exit_code: int = Field(default=1, ge=1, le=125)
    failure_marker: str = Field(default="", max_length=256)
    success_marker: str = Field(default="", max_length=256)
    vm_image: str = ""
    verification_runs: int = Field(default=1, ge=1, le=5)


@dataclass(frozen=True)
class ReviewInputs:
    manifest: Path
    task: MaintenanceTask
    files: dict[str, bytes]
    writable: frozenset[str]
    visible: frozenset[str]
    policy_sha256: str
    contract_sha256: str
    failure_exit_code: int
    failure_marker: str
    success_marker: str
    vm_image: str = ""
    verification_runs: int = 1

    @property
    def base_sha256(self) -> str:
        return _snapshot_digest(self.files)

    def candidate(self, changes: dict[str, str]) -> dict[str, bytes]:
        if not changes.keys() <= self.writable:
            raise ReviewError("候选改动超出允许范围或触碰了受保护文件")
        updated = self.files.copy()
        for name, text in changes.items():
            data = text.encode("utf-8")
            _text(data)
            updated[name] = data
        changed = [name for name in updated if updated[name] != self.files[name]]
        if not changed:
            raise ReviewError("候选没有实际改动")
        if len(changed) > 16 or sum(map(len, updated.values())) > MAX_TOTAL:
            raise ReviewError("单次最多修改 16 个文件，候选总量不超过 8 MiB")
        return updated

    def read_overlay(self, directory: Path) -> dict[str, str]:
        """Accept a sparse overlay or the full declared file set. Never silently ignore extra files."""
        if directory.is_symlink() or not directory.is_dir():
            raise ReviewError("候选目录无效")
        root = project_root(directory)
        workspace = self.task.workspace
        if root.is_relative_to(workspace) or workspace.is_relative_to(root):
            raise ReviewError("请将候选目录放在原项目之外")
        changes: dict[str, str] = {}
        try:
            for path in root.rglob("*"):
                if path.is_symlink() or path.is_junction():
                    raise ReviewError("候选目录中不允许链接")
                if path.is_dir():
                    continue
                name = path.relative_to(root).as_posix()
                if name not in self.files:
                    raise ReviewError("候选包含清单以外的文件")
                data = _read(root, name)
                if data != self.files[name]:
                    changes[name] = data.decode("utf-8")
        except OSError:
            raise ReviewError("候选文件无法读取") from None
        return changes


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ReviewError("清单不允许重复字段")
    return obj


def load_inputs(manifest: Path, *, project: Path | None = None) -> ReviewInputs:
    try:
        if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 128 * 1024:
            raise ReviewError("需要不超过 128 KiB 的本地 JSON 清单")
        manifest = _disk_path(manifest)
        payload = _read(manifest.parent, manifest.name)
        if len(payload) > 128 * 1024:
            raise ReviewError("需要不超过 128 KiB 的本地 JSON 清单")
        raw = json.loads(payload, object_pairs_hook=_unique_fields)
        data = _Manifest.model_validate(raw)
        if data.verification_runs > 1:
            markers = (data.failure_marker, data.success_marker)
            if any(not m.strip() or not m.isprintable() for m in markers) or markers[0].strip() == markers[1].strip():
                raise ReviewError("多轮验收必须提供不同的失败标记和通过标记")
        root = project_root(manifest.parent / data.workspace)
        if project is not None and root != project:
            raise ReviewError("清单指向了其他项目")
        if len(canonical(data.command).encode()) > 4096 or any(
            not item or not item.isprintable() for item in data.command
        ):
            raise ReviewError("验收命令无效")
        command = list(data.command)
        if not Path(command[0]).is_absolute() and ("/" in command[0] or "\\" in command[0]):
            raise ReviewError("命令首项需使用绝对路径或 PATH 中的程序名")
        if data.vm_image:
            validate_vm_image(data.vm_image)
            if len(command) != 4 or command[:3] != ["@python", "-I", "-B"] or not command[3].endswith(".py"):
                raise ReviewError("虚拟机验收仅支持 @python -I -B 加一个受保护的 Python 脚本")
            command[0] = GUEST_PYTHON
        else:
            executable = python_executable() if command[0] == "@python" else shutil.which(command[0])
            if not executable or not Path(executable).is_absolute():
                raise ReviewError("找不到验收命令")
            # Keep venv symlinks. Resolving sys.executable would silently switch Python environments.
            command[0] = executable
        task = MaintenanceTask(
            workspace=root,
            command=tuple(command),
            allowed_paths=tuple(_path(v, rule=True) for v in data.allowed_paths),
            protected_paths=tuple(_path(v, rule=True) for v in data.protected_paths),
            timeout_seconds=data.timeout_seconds,
        )
        paths = [_path(v) for v in data.files]
        if len({unicodedata.normalize("NFC", v).casefold() for v in paths}) != len(paths):
            raise ReviewError("文件路径重复或存在大小写冲突")
        for rule in (*task.protected_paths, *task.allowed_paths):
            if not any(name.startswith(rule) if rule.endswith("/") else name == rule for name in paths):
                raise ReviewError("每条路径规则必须与至少一个清单文件的拼写一致")
        protected = {v for v in paths if _matches_any(v, task.protected_paths)}
        if data.vm_image and (command[3] not in protected or command[3].startswith("-")):
            raise ReviewError("虚拟机入口必须是清单中受保护的 Python 脚本")
        writable = frozenset(v for v in paths if _matches_any(v, task.allowed_paths)) - protected
        if not protected or not writable or not set(data.context_paths).issubset(paths):
            raise ReviewError("请声明可修改源码、受保护验收文件和有效的上下文范围")
        if any(root / name == manifest for name in paths):
            raise ReviewError("清单自身不能作为输入")
        files = read_files(root, paths)
        # Preserve local v1 manifests, journal identities and portable receipts.
        policy = data.model_dump(exclude=set() if data.vm_image else {"vm_image"})
        if data.verification_runs == 1:
            policy.pop("verification_runs")
        return ReviewInputs(
            manifest,
            task,
            files,
            writable,
            writable.union(data.context_paths),
            digest({"policy": policy, "task": task.digest()}),
            digest({key: value for key, value in policy.items() if key != "workspace"}),
            data.failure_exit_code,
            data.failure_marker,
            data.success_marker,
            data.vm_image,
            data.verification_runs,
        )
    except ReviewError:
        raise
    except (OSError, ValueError, ValidationError, RecursionError, RuntimeError):
        raise ReviewError("请检查清单格式、文件路径和读取权限，清单中的文件须已存在且不能是链接") from None
