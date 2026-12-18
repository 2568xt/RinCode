"""Disposable, no-mount Python verifier for digest-pinned BoxLite images.

Never invoke a host process with the manifest command. Each check gets a
separate guest, and the only data transferred is the materialized snapshot.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import time
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from typing import Any

import portalocker

from rincode.config.loader import get_config_path
from rincode.maintenance.review_inputs import GUEST_PYTHON, ReviewError, ReviewInputs, validate_vm_image
from rincode.sandbox._runtime import ensure_pinned_image, network_spec

_GUEST_DIR = "/source"
_USER = "65534:65534"
_SETUP_TIMEOUT = 120
_CONTROL_TIMEOUT = 20
_SNAPSHOT = Path(__file__).with_name("_guest_snapshot.py").read_text(encoding="utf-8")


async def _scan(stream: AsyncIterator[str], marker: str) -> bool:
    """Drain, retaining only the overlap needed to match across SDK chunks."""
    found = False
    tail = ""
    async for chunk in stream:
        if marker and not found:
            text = tail + chunk
            found = marker in text
            tail = text[-(len(marker) - 1) :] if len(marker) > 1 else ""
    return found


async def _execute(box: Any, args: list[str], marker: str) -> tuple[int, bool]:
    job = await box.exec(GUEST_PYTHON, args, cwd=_GUEST_DIR, user=_USER)
    # Drain in parallel with wait. On cancellation, keep the SDK handles out
    # of a TaskGroup traceback cycle that can retain the Rust home lock.
    streams = [
        asyncio.create_task(_scan(job.stdout(), marker)),
        asyncio.create_task(_scan(job.stderr(), marker)),
    ]
    try:
        result = await job.wait()
        found = await asyncio.gather(*streams)
        return result.exit_code, any(found)
    except asyncio.CancelledError:
        # Ask the guest to release execution handles before stopping the VM.
        # Teardown still runs if the process already exited or the SDK stalls.
        with suppress(RuntimeError, TimeoutError):
            async with asyncio.timeout(2):
                await job.kill()
        raise
    finally:
        for task in streams:
            if not task.done():
                task.cancel()
        await asyncio.gather(*streams, return_exceptions=True)


async def _matches(box: Any, inputs: ReviewInputs, expected: str) -> bool:
    args = ["-I", "-S", "-B", "-c", _SNAPSHOT, *sorted(inputs.files)]
    async with asyncio.timeout(_CONTROL_TIMEOUT):
        code, matched = await _execute(box, args, expected)
    return code == 0 and matched


async def _check(box: Any, inputs: ReviewInputs, expected: str, marker: str) -> dict[str, Any]:
    if not await _matches(box, inputs, expected):
        raise ReviewError("来宾身份、网络路由或验收输入检查失败")
    started = time.monotonic()
    try:
        async with asyncio.timeout(inputs.task.timeout_seconds):
            code, found = await _execute(box, list(inputs.task.command[1:]), marker)
    except TimeoutError:
        # Teardown kills the whole guest, including descendants. Do not treat
        # a timed-out baseline as a reproduced bug or guess file integrity.
        return {
            "status": "timeout",
            "exit_code": None,
            "duration_ms": round((time.monotonic() - started) * 1000, 3),
            "timed_out": True,
            "marker_found": None,
            "inputs_unchanged": None,
        }
    return {
        "status": "passed" if code == 0 else "failed",
        "exit_code": code,
        "duration_ms": round((time.monotonic() - started) * 1000, 3),
        "timed_out": False,
        "marker_found": found if marker else None,
        "inputs_unchanged": await _matches(box, inputs, expected),
    }


async def _dispose(runtime: Any, box: Any) -> None:
    try:
        async with asyncio.timeout(_CONTROL_TIMEOUT):
            await box.stop()
    finally:
        async with asyncio.timeout(_CONTROL_TIMEOUT):
            if await runtime.get_info(box.id) is not None:
                await runtime.remove(box.id, force=True)
                if await runtime.get_info(box.id) is not None:
                    raise ReviewError("虚拟机回收失败")


async def open_runtime(home: Path) -> Any:
    """Only retry SDK lock acquisition, never creation, execution or cleanup."""
    import boxlite

    options = boxlite.Options(home_dir=str(home))
    # Cancelled SDK streams may keep the Rust runtime alive briefly after close.
    for delay in (0.05, 0.1, 0.2, 0.4, 0.8, 1.0):
        try:
            return boxlite.Boxlite(options)
        except RuntimeError as exc:
            if "Another BoxliteRuntime is already using directory" not in str(exc):
                raise
            await asyncio.sleep(delay)
    return boxlite.Boxlite(options)


async def _run(home: Path, root: Path, inputs: ReviewInputs, expected_hash: str, marker: str) -> dict[str, Any]:
    import boxlite

    options = boxlite.BoxOptions(
        image=inputs.vm_image,
        cpus=1,
        memory_mib=384,
        disk_size_gb=1,
        auto_remove=True,
        network=network_spec(False),
    )
    runtime = await open_runtime(home)
    box = None
    try:
        async with asyncio.timeout(_SETUP_TIMEOUT):
            if not await ensure_pinned_image(runtime, inputs.vm_image):
                raise ReviewError("虚拟机镜像记录与指定平台摘要不一致")
            box = await runtime.create(options)
            await box.start()
            await box.copy_in(
                str(root.resolve()), _GUEST_DIR, boxlite.CopyOptions(include_parent=False, follow_symlinks=False)
            )
        return await _check(box, inputs, expected_hash, marker)
    finally:
        try:
            if box is not None:
                await _dispose(runtime, box)
        finally:
            try:
                async with asyncio.timeout(_CONTROL_TIMEOUT):
                    closed = runtime.close()
                    if inspect.isawaitable(closed):
                        await closed
            finally:
                # Do not let an exception traceback own the SDK directory lock.
                del box, runtime


def runtime_directory(project: Path) -> Path:
    """BoxLite adds a per-box suffix to Unix socket names (104 bytes on macOS)."""
    override = os.getenv("RINCODE_REVIEW_VM_HOME")
    location = Path(override).expanduser() if override else get_config_path().parent / "sandbox" / "rv"
    if not location.is_absolute() or location.is_symlink():
        raise ReviewError("虚拟机缓存需要独立的本机绝对目录，不能使用符号链接")
    home = location.resolve()
    if home == home.parent or home.is_relative_to(project) or project.is_relative_to(home):
        raise ReviewError("虚拟机缓存必须位于项目之外的独立目录")
    if len(os.fsencode(home)) > 62:
        raise ReviewError("虚拟机通信路径过长，请将 RINCODE_REVIEW_VM_HOME 设置为不超过 62 字节的独立短目录")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (home / "runtime.guard").is_symlink():
        raise ReviewError("虚拟机缓存锁不能是链接")
    return home


def run_guest(root: Path, inputs: ReviewInputs, expected_hash: str, marker: str) -> dict[str, Any]:
    """Called by the synchronous verification service. Never fall back to local execution."""
    validate_vm_image(inputs.vm_image)
    home = runtime_directory(inputs.task.workspace)
    try:
        # The Rust runtime holds an exclusive lock per home. Keep this cache
        # separate from interactive sessions and serialize short-lived guests.
        with portalocker.Lock(home / "runtime.guard", timeout=_SETUP_TIMEOUT):
            return asyncio.run(_run(home, root, inputs, expected_hash, marker))
    except ReviewError:
        raise
    except Exception:
        raise ReviewError("BoxLite 验收失败，请检查 sandbox 依赖、虚拟化支持和镜像。未在本机运行补丁") from None
