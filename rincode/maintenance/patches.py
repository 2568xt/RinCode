"""Produce a real Git patch and verify those exact bytes on independent disposable copies."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from rincode.maintenance.acceptance import (
    _not_run_result,
    _run_command,
    _snapshot,
    _snapshot_digest,
    baseline_rejection,
    candidate_rejection,
)
from rincode.maintenance.review_inputs import MAX_DIFF, ReviewError, ReviewInputs, _read, read_files


def _materialize(root: Path, files: dict[str, bytes]) -> None:
    root.mkdir()
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as handle:
            handle.write(data)


def _environment(home: Path) -> dict[str, str]:
    # Never forward provider credentials, proxy URLs, Python paths or parent Git settings.
    # A command still runs as the local user. This is not an OS sandbox.
    env = {
        "PATH": os.defpath,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "TMPDIR": str(home),
        "TEMP": str(home),
        "TMP": str(home),
        "LANG": "en_US.UTF-8",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_CEILING_DIRECTORIES": str(home.parent.resolve()),
        "GIT_TERMINAL_PROMPT": "0",
    }
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return env


def _git(root: Path, args: list[str], *, data: bytes = b"", expected: int = 0) -> bytes:
    git = shutil.which("git")
    if not git or not Path(git).is_absolute():
        raise ReviewError("生成或复验补丁需要 Git")
    try:
        result = subprocess.run(
            [git, "-c", "core.quotePath=false", "-c", "core.autocrlf=false", *args],
            cwd=root,
            env=_environment(root),
            input=data,
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ReviewError("无法在临时目录中完成 Git 校验") from None
    if result.returncode != expected:
        raise ReviewError("无法生成补丁，或补丁不能完整应用到当前基线")
    return result.stdout


def replay(root: Path, inputs: ReviewInputs, patch: str, candidate_sha256: str) -> list[str]:
    """Only use in a fresh temporary directory. No Git commands run in the real project."""
    _materialize(root, inputs.files)
    _git(root, ["apply", "--no-index", "--whitespace=nowarn", "-"], data=patch.encode("utf-8"))
    snapshot = _snapshot(root)
    if _snapshot_digest(snapshot) != candidate_sha256 or snapshot.keys() != inputs.files.keys():
        raise ReviewError("实际补丁产物与候选摘要不一致")
    if any(snapshot[name] != inputs.files[name] for name in snapshot.keys() - inputs.writable):
        raise ReviewError("补丁修改了只读文件")
    return sorted(name for name in snapshot if snapshot[name] != inputs.files[name])


def _diff(root: Path) -> bytes:
    return _git(
        root,
        [
            "diff",
            "--no-index",
            "--no-prefix",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--full-index",
            "--text",
            "--",
            "a",
            "b",
        ],
        expected=1,
    )


_INDEX = re.compile(rb"index ([0-9a-f]{7,40})\.\.([0-9a-f]{7,40}) 100644")


def _equivalent_diff(supplied: bytes, generated: bytes) -> bool:
    """Only the two object IDs on an index line may be abbreviated."""
    if supplied == generated:
        return True
    left, right = supplied.split(b"\n"), generated.split(b"\n")
    if len(left) != len(right):
        return False
    for line, expected in zip(left, right, strict=True):
        if line != expected:
            short, full = _INDEX.fullmatch(line), _INDEX.fullmatch(expected)
            if not short or not full or any(not full[i].startswith(short[i]) for i in (1, 2)):
                return False
    return True


def read_patch_overlay(inputs: ReviewInputs, path: Path) -> dict[str, str]:
    """Import a text-only Git diff as an unapproved proposal, never as a receipt."""
    return import_patch(inputs, path)[0]


def import_patch(inputs: ReviewInputs, path: Path) -> tuple[dict[str, str], str]:
    """Keep the input digest separate from the normalized full-index patch digest."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_DIFF:
            raise ReviewError("需要不超过 192 KiB 的普通 Git 补丁文件")
        payload = _read(path.parent.resolve(strict=True), path.name)
        if len(payload) > MAX_DIFF or not payload.startswith(b"diff --git ") or b"\nGIT binary patch" in payload:
            raise ReviewError("只支持现有文本文件的标准 Git diff")
        with tempfile.TemporaryDirectory(prefix="rincode-import-") as directory:
            root = Path(directory)
            target = root / "b"
            _materialize(root / "a", inputs.files)
            _materialize(target, inputs.files)
            # A mode change, rename, creation or deletion adds a summary after
            # the NUL-terminated numstat. Refuse those before applying any bytes.
            stats = _git(target, ["apply", "--no-index", "--numstat", "--summary", "-z", "-"], data=payload)
            if not stats.endswith(b"\0"):
                raise ReviewError("补丁不能增删、重命名文件或变更权限")
            names: set[str] = set()
            for row in stats[:-1].split(b"\0"):
                fields = row.split(b"\t")
                if len(fields) != 3 or not fields[0].isdigit() or not fields[1].isdigit():
                    raise ReviewError("无效的文本补丁统计")
                name = fields[2].decode("utf-8")
                if name not in inputs.writable or name in names or len(names) >= 16:
                    raise ReviewError("补丁涉及未授权、重复或过多的文件")
                names.add(name)
            _git(target, ["apply", "--no-index", "--whitespace=nowarn", "-"], data=payload)
            changed = read_files(target, list(names))
            if not _equivalent_diff(payload, _diff(root)):
                raise ReviewError("补丁与当前基线不一致，请使用默认上下文和 --full-index 重新生成")
            return {name: data.decode("utf-8") for name, data in changed.items()}, hashlib.sha256(payload).hexdigest()
    except (OSError, UnicodeError):
        raise ReviewError("无法读取 Git 补丁或还原候选文件") from None


def build_patch(inputs: ReviewInputs, candidate: dict[str, bytes]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="rincode-diff-") as directory:
        root = Path(directory)
        _materialize(root / "a", inputs.files)
        _materialize(root / "b", candidate)
        patch = _diff(root)
        if not patch or len(patch) > MAX_DIFF:
            raise ReviewError("补丁为空或超过 192 KiB，请缩小任务范围")
        text = patch.decode("utf-8")
        candidate_hash = _snapshot_digest(candidate)
        replay(root / "replay", inputs, text, candidate_hash)
    return {
        "changed_paths": sorted(name for name, data in candidate.items() if inputs.files[name] != data),
        "candidate_sha256": candidate_hash,
        "patch_sha256": hashlib.sha256(patch).hexdigest(),
        "diff": text,
    }


def _check(root: Path, inputs: ReviewInputs, expected_hash: str, marker: str) -> dict[str, Any]:
    if inputs.vm_image:
        from rincode.maintenance.boxlite_check import run_guest

        return run_guest(root, inputs, expected_hash, marker)
    with tempfile.TemporaryDirectory(prefix="rincode-check-home-") as home:
        result = _run_command(
            root, inputs.task.command, inputs.task.timeout_seconds, env=_environment(Path(home)), marker=marker
        )
    try:
        result["inputs_unchanged"] = _snapshot_digest(read_files(root, list(inputs.files))) == expected_hash
    except (OSError, ReviewError):
        result["inputs_unchanged"] = False
    return result


def _receipt(result: dict[str, Any]) -> dict[str, Any]:
    # Test output may contain credentials and local paths. Never put it into project history.
    return {
        key: result.get(key)
        for key in ("status", "exit_code", "duration_ms", "timed_out", "marker_found", "inputs_unchanged")
    }


def run_pair(inputs: ReviewInputs, patch: str, candidate_sha256: str) -> tuple[dict[str, Any], str, str]:
    """Use a new checkout for each side. A passing baseline can be intermittent in a multi-run study."""
    with tempfile.TemporaryDirectory(prefix="rincode-before-") as before:
        baseline_root = Path(before) / "project"
        _materialize(baseline_root, inputs.files)
        baseline = _check(baseline_root, inputs, inputs.base_sha256, inputs.failure_marker)
    before_reason = baseline_rejection(baseline, inputs.failure_exit_code, inputs.failure_marker)
    if baseline["inputs_unchanged"] is False:
        before_reason = "baseline_mutated_inputs"
    candidate = _not_run_result()
    after_reason = ""
    if not before_reason or (
        inputs.verification_runs > 1 and baseline["status"] == "passed" and baseline["inputs_unchanged"] is True
    ):
        with tempfile.TemporaryDirectory(prefix="rincode-after-") as after:
            candidate_root = Path(after) / "project"
            replay(candidate_root, inputs, patch, candidate_sha256)
            candidate = _check(candidate_root, inputs, candidate_sha256, inputs.success_marker)
        after_reason = candidate_rejection(candidate, inputs.success_marker)
        if candidate["inputs_unchanged"] is False:
            after_reason = "candidate_mutated_inputs"
    return {"baseline": _receipt(baseline), "candidate": _receipt(candidate)}, before_reason, after_reason
