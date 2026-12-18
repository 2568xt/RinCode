"""Execution policy, copy-only guest tests and explicitly opt-in BoxLite integration."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from rincode.maintenance import boxlite_check as vm
from rincode.maintenance import patches
from rincode.maintenance.acceptance import MaintenanceConfigError, load_task_manifest
from rincode.maintenance.handoff import recheck
from rincode.maintenance.review import ReviewService
from rincode.maintenance.review_inputs import GUEST_PYTHON, ReviewError, load_inputs

IMAGE = "docker.io/library/python@sha256:" + "1" * 64
CHECK = """import os, sys, time
from pathlib import Path
assert os.geteuid() == os.getegid() == 65534
assert not Path("unlisted").exists() and not os.getenv("REVIEW_VM_PROBE")
assert not any(line.split()[1] == "00000000" for line in Path("/proc/net/route").read_text().splitlines()[1:])
Path("scratch").write_text("guest only")
value = Path("source.txt").read_text()
if value == "old":
    sys.exit("reproduced")
if value == "mutate":
    Path("source.txt").write_text("changed")
if value == "timeout":
    time.sleep(30)
print("accepted")
"""


def _case(base: Path, image: str = IMAGE, **changes) -> Path:
    root = base / "project"
    root.mkdir()
    (root / "source.txt").write_bytes(b"old")
    (root / "unlisted").write_bytes(b"host")
    (root / "test.py").write_text(CHECK, encoding="utf-8")
    data = {
        "workspace": "project",
        "vm_image": image,
        "files": ["source.txt", "test.py"],
        "allowed_paths": ["source.txt"],
        "protected_paths": ["test.py"],
        "command": ["@python", "-I", "-B", "test.py"],
        "failure_marker": "reproduced",
        "success_marker": "accepted",
        "timeout_seconds": 3,
    }
    manifest = base / "task.json"
    manifest.write_text(json.dumps({**data, **changes}), encoding="utf-8")
    return manifest


def _submit(manifest, change="new"):
    inputs = load_inputs(manifest)
    service = ReviewService(inputs.task.workspace)
    proposal = asyncio.run(
        service.propose(
            inputs, request_id=change, source="import", overlay={"source.txt": change}, instruction="repair"
        )
    )
    return service, (proposal["id"], proposal["digest"])


@pytest.mark.parametrize(
    "changes",
    [
        {"image": "python:3.12"},
        {"image": IMAGE + "\n"},
        {"image": IMAGE.replace("docker.io", "other")},
        {"image": IMAGE[:-1]},
        {"command": ["python3", "-I", "-B", "test.py"]},
        {"command": ["@python", "-I", "-B", "-c", "test.py"]},
        {"command": ["@python", "-I", "-B", "-x.py"]},
        {"command": ["@python", "-I", "-B", "undeclared.py"]},
        {"command": ["@python", "-I", "-B", "test.py"], "protected_paths": ["source.txt"]},
    ],
)
def test_guest_requires_pinned_python_and_protected_script(tmp_path, changes):
    with pytest.raises(ReviewError):
        load_inputs(_case(tmp_path, **changes))


def test_legacy_accept_cannot_bypass_vm_selection(tmp_path):
    with pytest.raises(MaintenanceConfigError, match="verify --vm-image"):
        load_task_manifest(_case(tmp_path))


def test_no_digest_downgrade_or_registry_access_before_confirmation(tmp_path, monkeypatch):
    manifest = _case(tmp_path)
    inputs = load_inputs(manifest)
    assert inputs.task.command == (GUEST_PYTHON, "-I", "-B", "test.py")
    service, target = _submit(manifest)
    assert service.get(target[0])["vm_image"] == IMAGE
    monkeypatch.setattr(patches, "_run_command", lambda *a, **kw: pytest.fail("host ran task"))
    monkeypatch.setattr(vm, "run_guest", lambda *a: pytest.fail("guest ran before approval"))
    for options in [
        {},
        {"trust_local": True},
        {"vm_image": IMAGE, "trust_local": True},
        {"vm_image": IMAGE[:-1] + "0"},
    ]:
        with pytest.raises(ReviewError, match="vm-image"):
            service.verify(*target, **options)
        assert service.get(target[0])["state"] == "pending"
    raw = json.loads(manifest.read_bytes())
    for alt_image in [IMAGE[:-1] + "0", ""]:
        manifest.write_text(json.dumps({**raw, "vm_image": alt_image}))
        other = load_inputs(manifest)
        assert other.policy_sha256 != inputs.policy_sha256 and other.contract_sha256 != inputs.contract_sha256
        assert service.get(target[0])["stale"]
        with pytest.raises(ReviewError):
            service.verify(*target, trust_local=not alt_image, vm_image=alt_image)


def test_local_manifest_does_not_accept_vm_confirmation(tmp_path):
    manifest = _case(tmp_path, "")
    inputs = load_inputs(manifest)
    raw = json.loads(manifest.read_bytes())
    del raw["vm_image"]
    manifest.write_text(json.dumps(raw))
    assert load_inputs(manifest) == inputs
    service, target = _submit(manifest)
    for options in [{"vm_image": IMAGE}, {"trust_local": True, "vm_image": IMAGE}]:
        with pytest.raises(ReviewError, match="trust-local"):
            service.verify(*target, **options)
    assert service.get(target[0])["state"] == "pending"


@pytest.mark.parametrize("choice", ["long", "relative", "workspace", "subdir", "parent", "symlink"])
def test_runtime_directory_rejects_unsafe_or_too_long_paths_before_creation(tmp_path, monkeypatch, choice):
    project = tmp_path / "project"
    project.mkdir()
    link = tmp_path / "link"
    link.symlink_to(project, target_is_directory=True)
    value = {
        "long": tmp_path / ("x" * 70),
        "relative": "relative",
        "workspace": project,
        "subdir": project / "cache",
        "parent": tmp_path,
        "symlink": link,
    }[choice]
    monkeypatch.setenv("RINCODE_REVIEW_VM_HOME", str(value))
    with pytest.raises(ReviewError):
        vm.runtime_directory(project)
    assert not list(project.iterdir())
    assert not (tmp_path / ("x" * 70)).exists()


def test_vm_dependency_unavailable_never_uses_the_host(tmp_path, monkeypatch):
    monkeypatch.setattr(vm, "runtime_directory", lambda project: tmp_path)
    service, target = _submit(_case(tmp_path))
    monkeypatch.setattr(patches, "_run_command", lambda *a, **kw: pytest.fail("host fallback"))
    monkeypatch.setitem(sys.modules, "boxlite", None)
    with pytest.raises(ReviewError):
        service.verify(*target, vm_image=IMAGE)
    assert service.get(target[0])["reason"] == "verification_setup_failed"
    with pytest.raises(ReviewError):
        service.decide(*target, "approve")


async def test_stream_scan_drains_after_split_marker():
    read = []

    async def stream():
        for part in ["x" * 65536, "1", "22", "3", "y" * 65536]:
            read.append(len(part))
            yield part

    assert await vm._scan(stream(), "1223")
    assert read == [65536, 1, 2, 1, 65536]
    assert not await vm._scan(stream(), "123")


@pytest.mark.parametrize("failure", ["image", "start", "copy_in", "exec", "stop"])
def test_guest_lifecycle_never_publishes_on_incomplete_setup_or_teardown(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(vm, "runtime_directory", lambda project: tmp_path)
    service, target = _submit(_case(tmp_path))
    sdk = MagicMock()
    runtime = sdk.Boxlite.return_value
    box = MagicMock(id="only-this-guest", start=AsyncMock(), stop=AsyncMock(), copy_in=AsyncMock(), exec=AsyncMock())
    runtime.create = AsyncMock(return_value=box)
    image_id = "other" if failure == "image" else IMAGE.partition("@")[2]
    runtime.images.list = AsyncMock(return_value=[SimpleNamespace(reference=IMAGE, id=image_id)])
    runtime.get_info = AsyncMock(side_effect=[box, None])
    runtime.remove = AsyncMock()
    runtime.close = AsyncMock()
    if failure != "image":
        getattr(box, failure).side_effect = RuntimeError("do-not-disclose")
    if failure == "stop":
        monkeypatch.setattr(vm, "_check", AsyncMock(return_value={"status": "passed"}))
    monkeypatch.setitem(sys.modules, "boxlite", sdk)
    monkeypatch.setattr(patches, "_run_command", lambda *a, **kw: pytest.fail("host fallback"))
    with pytest.raises(ReviewError) as error:
        service.verify(*target, vm_image=IMAGE)
    assert "do-not-disclose" not in str(error.value)
    assert service.get(target[0])["state"] == "failed"
    sdk.NetworkSpec.assert_called_once_with(mode="disabled")
    options = sdk.BoxOptions.call_args.kwargs
    assert options["image"] == IMAGE and options["auto_remove"] is True
    assert not {"volumes", "env", "ports", "secrets"} & options.keys()
    assert options["network"] is sdk.NetworkSpec.return_value
    runtime.close.assert_awaited_once()
    if failure == "image":
        runtime.create.assert_not_awaited()
        box.start.assert_not_awaited()
        box.exec.assert_not_awaited()
        runtime.remove.assert_not_awaited()
    else:
        box.stop.assert_awaited_once()
        runtime.remove.assert_awaited_once_with("only-this-guest", force=True)
    if failure == "exec":
        assert box.exec.call_args.args[0] == GUEST_PYTHON
        assert box.exec.call_args.kwargs == {"cwd": "/source", "user": "65534:65534"}
        sdk.CopyOptions.assert_called_once_with(include_parent=False, follow_symlinks=False)
        assert Path(box.copy_in.call_args.args[0]) != service.journal.project


@pytest.fixture(scope="module")
def vm_state():
    # Default pytest temporary homes can exceed macOS socket limits.
    if configured := os.environ.get("RINCODE_HOME"):
        yield configured
    else:
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="rc-vm-") as path:
            yield str(Path(path).resolve())


@pytest.mark.real_vm
def test_real_vm_receipt_replay_mutation_timeout_and_cleanup(tmp_path, monkeypatch, vm_state):
    """Use only a digest explicitly supplied by the test operator."""
    image = os.environ.get("RINCODE_TEST_VM_IMAGE")
    if not image:
        pytest.fail("Set RINCODE_TEST_VM_IMAGE to the trusted Python image for this platform")
    monkeypatch.setenv("RINCODE_HOME", vm_state)
    monkeypatch.setenv("REVIEW_VM_PROBE", "must-stay-on-host")
    monkeypatch.setattr(patches, "_run_command", lambda *a, **kw: pytest.fail("host fallback"))
    manifest = _case(tmp_path, image)
    inputs = load_inputs(manifest)
    service, target = _submit(manifest)
    result = service.verify(*target, vm_image=image)
    assert result["state"] == "verified", result["reason"]
    assert result["checks"]["baseline"]["exit_code"] == 1
    assert result["checks"]["candidate"]["exit_code"] == 0
    service.decide(*target, "approve")
    bundle = service.export(*target)
    recipient = tmp_path / "other"
    shutil.copytree(tmp_path / "project", recipient / "project")
    copy = shutil.copyfile(manifest, recipient / "task.json")
    args = copy, Path(bundle["path"]), bundle["receipt_sha256"]
    with pytest.raises(ReviewError, match="vm-image"):
        recheck(*args, trust_local=True)
    assert recheck(*args, vm_image=image)["state"] == "verified"
    for value, reason in [("mutate", "candidate_mutated_inputs"), ("timeout", "candidate_timeout")]:
        service, target = _submit(manifest, value)
        result = service.verify(*target, vm_image=image)
        assert result["state"] == "failed" and result["reason"] == reason, result["reason"]
        assert result["checks"]["candidate"]["timed_out"] == (value == "timeout")
        assert load_inputs(manifest).files == inputs.files
    for root in (tmp_path / "project", recipient / "project"):
        assert not (root / "scratch").exists()
        assert (root / "unlisted").read_bytes() == b"host"


@pytest.mark.parametrize("actual", [IMAGE.partition("@")[2], "wrong-platform"])
async def test_cold_image_pull_rechecks_manifest_id_and_warm_run_does_not_pull(actual):
    from rincode.sandbox._runtime import ensure_pinned_image

    runtime = MagicMock()
    images = [SimpleNamespace(reference=IMAGE, id=actual)]
    runtime.images.list = AsyncMock(side_effect=[[], images, images])
    runtime.images.pull = AsyncMock()
    assert await ensure_pinned_image(runtime, IMAGE) == (actual != "wrong-platform")
    assert await ensure_pinned_image(runtime, IMAGE) == (actual != "wrong-platform")
    runtime.images.pull.assert_awaited_once_with(IMAGE)


@pytest.mark.real_vm
async def test_live_sandbox_executor_enforces_read_only_mount_and_disabled_network(tmp_path, monkeypatch, vm_state):
    """Exercise the interactive executor only on disposable test directories."""
    import inspect

    import portalocker

    from rincode.maintenance.review_inputs import validate_vm_image
    from rincode.sandbox import _runtime
    from rincode.sandbox.boxlite_executor import BoxliteExecutor

    image = os.environ.get("RINCODE_TEST_VM_IMAGE", "")
    validate_vm_image(image)
    monkeypatch.setenv("RINCODE_HOME", vm_state)
    workspace, reference = tmp_path / "work", tmp_path / "reference"
    workspace.mkdir()
    reference.mkdir()
    original = reference / "example"
    original.write_bytes(b"expected")
    home = vm.runtime_directory(workspace)
    with portalocker.Lock(home / "runtime.guard", timeout=60):
        runtime = await vm.open_runtime(home)
        monkeypatch.setattr(_runtime, "get_boxlite_runtime", lambda: runtime)
        executor = BoxliteExecutor(
            image=image,
            workspace=workspace,
            allow_net=False,
            cpus=1,
            memory_mib=384,
            disk_size_gb=1,
            extra_volumes=[[str(reference), "/reference", "ro"]],
        )
        try:
            await executor.start()
            try:
                result = await executor.exec(
                    'set -eu; test "$(cat /reference/example)" = expected; '
                    "if echo bad >/reference/example; then exit 5; fi; "
                    'test -z "$(awk \'$2=="00000000"{print}\' /proc/net/route)"; '
                    "printf ok >/workspace/generated; printf passed"
                )
                assert result.exit_code == 0 and result.stdout.strip() == "passed"
            finally:
                await executor.stop()
            assert original.read_bytes() == b"expected"
            assert (workspace / "generated").read_bytes() == b"ok"
        finally:
            closed = runtime.close()
            if inspect.isawaitable(closed):
                await closed


@pytest.mark.parametrize(
    "error,retries", [("Another BoxliteRuntime is already using directory: vm", 2), ("invalid", 0)]
)
async def test_retry_is_limited_to_sdk_directory_lock_before_creation(tmp_path, monkeypatch, error, retries):
    sdk = MagicMock()
    sdk.Boxlite.side_effect = [RuntimeError(error), RuntimeError(error), "runtime"]
    monkeypatch.setitem(sys.modules, "boxlite", sdk)
    monkeypatch.setattr(vm.asyncio, "sleep", AsyncMock())
    if retries:
        assert await vm.open_runtime(tmp_path) == "runtime"
    else:
        with pytest.raises(RuntimeError, match="invalid"):
            await vm.open_runtime(tmp_path)
    assert sdk.Boxlite.call_count == 1 + retries


async def test_execution_timeout_kills_guest_job_and_propagates_cancellation():
    async def stream():
        await asyncio.Event().wait()
        yield "never"

    job = MagicMock(stdout=stream, stderr=stream, wait=asyncio.Event().wait, kill=AsyncMock())
    box = MagicMock(exec=AsyncMock(return_value=job))
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(vm._execute(box, ["-B"], "ok"), timeout=0.02)
    job.kill.assert_awaited_once()
