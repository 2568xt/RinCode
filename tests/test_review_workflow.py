"""End-to-end contracts for the local review boundary, including real Git and child processes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rincode.cli.commands import app
from rincode.cli.desktop_changes import register_desktop_change_methods
from rincode.maintenance.generation import GenerationError, GenerationResult
from rincode.maintenance.handoff import recheck
from rincode.maintenance.review import ReviewService
from rincode.maintenance.review_inputs import ReviewError, load_inputs
from rincode.tui_rpc.dispatcher import Dispatcher

CHECK = """import os
from pathlib import Path
if os.getenv('CUSTOM_PRIVATE_VALUE') or Path('hidden.txt').exists():
    raise SystemExit(7)
print("do-not-persist-verifier-output")
if Path('src/模块 data.txt').read_bytes() != b'fixed':
    raise SystemExit('baseline reproduced')
print('candidate passed')
"""


@pytest.fixture
def case(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CUSTOM_PRIVATE_VALUE", "not-shared-with-tests")
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src/模块 data.txt").write_bytes(b"wrong")
    (project / "check.py").write_text(CHECK)
    (project / "context.md").write_text("available but immutable")
    (project / "hidden.txt").write_text("intentionally not in the manifest")
    manifest = tmp_path / "task.json"
    manifest.write_text(
        json.dumps(
            {
                "workspace": "project",
                "command": [sys.executable, "-I", "-B", "check.py"],
                "allowed_paths": ["src/"],
                "protected_paths": ["check.py"],
                "files": ["src/模块 data.txt", "check.py", "context.md"],
                "context_paths": ["context.md"],
                "failure_marker": "baseline reproduced",
                "success_marker": "candidate passed",
                "timeout_seconds": 3,
            }
        )
    )
    return manifest


def _modify(manifest, **values):
    manifest.write_text(json.dumps({**json.loads(manifest.read_text()), **values}))


def _service(manifest):
    return ReviewService(manifest.parent / "project")


def _submit(manifest, request="abc-1", *, content="fixed"):
    return asyncio.run(
        _service(manifest).propose(
            load_inputs(manifest),
            instruction="按团队隔离",
            source="import",
            request_id=request,
            overlay={"src/模块 data.txt": content},
        )
    )


def _verified(manifest):
    change = _submit(manifest)
    result = _service(manifest).verify(change["id"], change["digest"], trust_local=True)
    assert result["state"] == "verified", result
    return result


def test_approved_artifact_is_replayable_and_never_applied_to_checkout(case, tmp_path):
    verified = _verified(case)
    service = _service(case)
    target = (verified["id"], verified["digest"])
    approved = service.decide(*target, "approve", "看过补丁与验收命令")
    assert approved["state"] == "approved"
    assert approved["checks"]["baseline"]["exit_code"] == 1
    assert approved["checks"]["candidate"]["exit_code"] == 0
    assert approved["audit_sha256"] != verified["audit_sha256"]
    artifact = service.export(*target)
    assert _service(case).export(*target) == artifact
    patch = Path(artifact["path"])
    assert hashlib.sha256(patch.read_bytes()).hexdigest() == artifact["sha256"] == verified["patch_sha256"]
    assert patch.read_text() == verified["diff"]
    project = service.journal.project
    assert not patch.is_relative_to(project)
    assert (project / "src/模块 data.txt").read_text() == "wrong"
    disposable = tmp_path / "independent"
    shutil.copytree(project, disposable)
    for options in (["--check"], []):
        subprocess.run(["git", "apply", "--no-index", *options, str(patch)], cwd=disposable, check=True)
    assert (disposable / "src/模块 data.txt").read_bytes() == b"fixed"
    history = service.get(verified["id"])
    assert [event["state"] for event in history["events"]] == [
        "generating",
        "pending",
        "verifying",
        "verified",
        "approved",
        "approved",
    ]
    assert "do-not-persist" not in json.dumps(history)
    assert "do-not-persist-verifier-output" not in service.journal.database.read_bytes().decode(errors="ignore")
    patch.write_bytes(b"existing external edits")
    with pytest.raises(ReviewError, match="保留"):
        service.export(*target)
    assert patch.read_bytes() == b"existing external edits"


def test_model_inventory_and_protected_precedence(case):
    _modify(case, allowed_paths=["src/", "check.py"])
    inputs = load_inputs(case)
    assert inputs.visible == {"src/模块 data.txt", "context.md"}
    assert inputs.writable == {"src/模块 data.txt"}
    with pytest.raises(ReviewError):
        inputs.candidate({"check.py": "changed"})
    with pytest.raises(ReviewError):
        inputs.candidate({"context.md": "changed"})
    with pytest.raises(ReviewError):
        inputs.candidate({"src/模块 data.txt": "wrong"})
    with pytest.raises(ReviewError):
        inputs.candidate({"src/模块 data.txt": "\x00"})


@pytest.mark.parametrize(
    "bad",
    [
        "a/../file.py",
        "../task.json",
        ".",
        "/tmp/outside",
        "a\\b",
        ".git/config",
        "a//b",
        ".env",
        ".env.test",
        "id.pem",
        ".rincode/history",
        "file\n.txt",
        "C:/etc",
        "src/模块 data.txt/",
        "a\u202e.py",
    ],
)
def test_path_rules_fail_closed(case, bad):
    files = json.loads(case.read_text())["files"]
    _modify(case, files=files + [bad])
    with pytest.raises(ReviewError):
        load_inputs(case)


@pytest.mark.parametrize(
    "values",
    [
        {"timeout_seconds": True},
        {"timeout_seconds": 0},
        {"timeout_seconds": float("inf")},
        {"unknown_field": "typo"},
        {"protected_paths": ["missing"]},
        {"context_paths": ["hidden.txt"]},
        {"command": ["./check.py"]},
        {"failure_exit_code": 0},
        {"files": ["check.py", "src/模块 data.txt", "CHECK.PY"]},
    ],
)
def test_invalid_policy(case, values):
    _modify(case, **values)
    with pytest.raises(ReviewError):
        load_inputs(case)


def test_reject_duplicate_json_keys_and_links(case, tmp_path):
    text = case.read_text()
    case.write_text('{"workspace":"other",' + text[1:])
    with pytest.raises(ReviewError, match="重复字段"):
        load_inputs(case)
    case.write_text(text)
    project = tmp_path / "project"
    (project / "alias").symlink_to(project / "src", target_is_directory=True)
    _modify(case, files=["check.py", "alias/模块 data.txt", "src/模块 data.txt", "context.md"])
    with pytest.raises(ReviewError):
        load_inputs(case)
    case.write_text(text)
    candidate = tmp_path / "outside"
    candidate.mkdir()
    (candidate / "check.py").symlink_to(project / "check.py")
    with pytest.raises(ReviewError):
        load_inputs(case).read_overlay(candidate)


def test_admission_is_idempotent_only_for_identical_request(case):
    first = _submit(case)
    second = _submit(case)
    assert first["id"] == second["id"] and second["replayed"]
    assert not first["replayed"]
    with pytest.raises(ReviewError, match="请求编号"):
        _submit(case, content="other")
    assert _service(case).journal.page()["total"] == 1


@pytest.mark.parametrize("change", ["src/模块 data.txt", "context.md", "check.py", "policy"])
def test_stale_reverify_approval_and_export_fail_closed(case, change):
    verified = _verified(case)
    service = _service(case)
    target = (verified["id"], verified["digest"])
    source = case if change == "policy" else case.parent / "project" / change
    original = source.read_bytes()
    for action in ("decision", "export"):
        if change == "policy":
            _modify(case, timeout_seconds=123)
        else:
            source.write_text("drift")
        assert service.get(target[0])["stale"]
        with pytest.raises(ReviewError, match="变化"):
            if action == "decision":
                service.decide(*target, "approve")
            else:
                service.export(*target)
        source.write_bytes(original)
        if action == "decision":
            service.decide(*target, "approve")
    assert not (service.journal.directory / "exports").exists()


def test_digest_and_human_decision_gates(case):
    change = _submit(case)
    service = _service(case)
    target = (change["id"], change["digest"])
    with pytest.raises(ReviewError):
        service.decide(*target, "approve")
    with pytest.raises(ReviewError):
        service.verify(*target, trust_local=False)
    with pytest.raises(ReviewError):
        service.verify(target[0], "0" * 64, trust_local=True)
    with pytest.raises(ReviewError):
        service.export(*target)
    (case.parent / "project" / "check.py").write_text("changed")
    with pytest.raises(ReviewError, match="变化"):
        service.verify(*target, trust_local=True)
    assert service.decide(*target, "reject")["state"] == "rejected"
    with pytest.raises(ReviewError):
        service.decide(*target, "approve")
    with pytest.raises(ReviewError):
        service.verify(*target, trust_local=True)


@pytest.mark.parametrize(
    "code,reason",
    [
        ("print('ok')", "baseline_did_not_fail"),
        ("raise SystemExit(2)", "baseline_unexpected_exit"),
        ("raise SystemExit('unrelated')", "baseline_marker_missing"),
        (CHECK.replace("candidate passed", "not passed"), "candidate_marker_missing"),
        (CHECK.replace("b'fixed'", "b'not_this'"), "candidate_did_not_pass"),
        (CHECK + "\nimport time; time.sleep(3)", "candidate_timeout"),
    ],
)
def test_failure_receipts_and_no_automatic_retry(case, code, reason):
    (case.parent / "project" / "check.py").write_text(code)
    if reason == "candidate_timeout":
        _modify(case, timeout_seconds=0.75)
    change = _submit(case)
    target = (change["id"], change["digest"])
    service = _service(case)
    failed = service.verify(*target, trust_local=True)
    assert failed["state"] == "failed" and failed["reason"] == reason
    if reason.startswith("baseline_"):
        assert failed["checks"]["candidate"]["status"] == "not_run"
    with pytest.raises(ReviewError):
        service.verify(*target, trust_local=True)
    with pytest.raises(ReviewError):
        service.decide(*target, "approve")
    assert _submit(case)["state"] == "failed"


def test_change_during_verification_is_not_admitted(case):
    check = case.parent / "project" / "check.py"
    other = check.with_name("context.md")
    check.write_text(CHECK + f"\nPath({str(other)!r}).write_text('concurrent commit')\n")
    change = _submit(case)
    result = _service(case).verify(change["id"], change["digest"], trust_local=True)
    assert result["checks"]["candidate"]["status"] == "passed"
    assert result["state"] == "failed" and result["reason"] == "inputs_changed_during_verification"


def test_concurrent_duplicates_use_one_provider_and_one_journal_entry(case):
    barrier = threading.Barrier(12)
    calls = []

    async def generation():
        calls.append(1)
        await asyncio.sleep(0.1)
        return GenerationResult({"src/模块 data.txt": "fixed"}, "will not persist", 2, 3)

    def invoke(_):
        barrier.wait(timeout=10)
        service = _service(case)
        return asyncio.run(
            service.propose(
                load_inputs(case),
                request_id="same",
                instruction="repair",
                source="model",
                model="fake",
                generate=generation,
            )
        )

    with ThreadPoolExecutor(12) as pool:
        responses = list(pool.map(invoke, range(12)))
    assert len({response["id"] for response in responses}) == 1
    assert [response["replayed"] for response in responses].count(False) == 1
    assert len(calls) == 1
    store = _service(case)
    final = store.get(responses[0]["id"])
    assert store.journal.page()["total"] == 1
    assert len(list(store.journal.directory.glob("*.lock"))) == 1
    assert final["state"] == "pending"
    assert final["tool_calls"] == 2 and final["provider_calls"] == 3
    assert "will not persist" not in str(final)


def test_parallel_decisions_have_exactly_one_winner(case):
    verified = _verified(case)
    barrier = threading.Barrier(10)

    def decide(index):
        service = _service(case)
        barrier.wait(timeout=10)
        try:
            return service.decide(
                verified["id"], verified["digest"], "approve" if index % 2 else "reject", f"choice-{index}"
            )["state"]
        except ReviewError:
            return None

    with ThreadPoolExecutor(10) as pool:
        results = list(pool.map(decide, range(10)))
    decisions = [state for state in results if state is not None]
    history = _service(case).get(verified["id"])
    assert decisions == [history["state"]]
    assert len(history["events"]) == 5
    assert history["events"][-1]["note"].startswith("choice-")


def test_cancelling_and_failing_during_generation_preserves_known_counts_only(case):
    service = _service(case)
    for index, error in enumerate(
        (asyncio.CancelledError(), GenerationError("stopped", provider_calls=3, tool_calls=2))
    ):

        async def generate():
            raise error

        request = dict(
            request_id=f"attempt-{index}", instruction="repair", source="model", model="fake", generate=generate
        )
        with pytest.raises((asyncio.CancelledError, ReviewError)):
            asyncio.run(service.propose(load_inputs(case), **request))
        result = asyncio.run(service.propose(load_inputs(case), **request))
        assert result["replayed"]
        if index == 0:
            assert (
                result["state"] == "interrupted" and result["tool_calls"] is None and result["provider_calls"] is None
            )
        else:
            assert result["state"] == "failed" and result["tool_calls"] == 2 and result["provider_calls"] == 3
        assert result["diff"] == ""


def test_lost_process_is_reconciled_without_replaying_verifier(case):
    change = _submit(case)
    code = """
import os,sys
from pathlib import Path
from rincode.maintenance.review import ReviewService
service = ReviewService(Path(sys.argv[1]))
with service.journal.owner(sys.argv[2]):
    record = service.journal.get(sys.argv[2])
    service.journal.advance(record, 'verifying', 'verification_started')
    os._exit(43)
"""
    rc = subprocess.run(
        [sys.executable, "-I", "-c", code, str(case.parent / "project"), change["id"]],
        timeout=10,
    )
    assert rc.returncode == 43
    final = _service(case).get(change["id"])
    assert final["state"] == "interrupted" and final["reason"] == "worker_lost"
    assert final["checks"] is None
    assert _submit(case)["state"] == "interrupted"


def test_events_are_immutable_and_projection_corruption_blocks_approval(case):
    change = _verified(case)
    service = _service(case)
    db = sqlite3.connect(service.journal.database)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append only"):
            db.execute("UPDATE transitions SET entry='{}'")
        db.execute("UPDATE inbox SET head='invalid'")
        db.commit()
    finally:
        db.close()
    with pytest.raises(ReviewError, match="完整性"):
        service.decide(change["id"], change["digest"], "approve")


def test_project_and_rpc_contract_enforce_the_review_boundary(case, tmp_path):
    pending = _submit(case)
    dispatcher = Dispatcher()
    project = case.parent / "project"
    register_desktop_change_methods(dispatcher, project)

    def call(name, params):
        return asyncio.run(
            dispatcher.dispatch({"method": f"desktop.changes.{name}", "params": params, "id": 1, "jsonrpc": "2.0"})
        )

    assert set(dispatcher.methods()) == {f"desktop.changes.{m}" for m in ("list", "get", "decide", "export")}
    assert call("verify", {})["error"]["code"] == -32601
    assert call("list", {"state": "pending"})["result"]["total"] == 1
    assert call("list", {"state": "approved"})["result"]["total"] == 0
    target = {"id": pending["id"], "digest": pending["digest"]}
    action = {**target, "decision": "approve"}
    for method, params in [
        ("list", {"project": str(tmp_path)}),
        ("list", {"limit": True}),
        ("list", {"offset": -1}),
        ("list", {"limit": 101}),
        ("get", {"id": "../x"}),
        ("get", {"id": target["id"], "directory": str(project)}),
        ("decide", action),
        ("decide", {**action, "note": "x" * 501}),
        ("export", {**target, "path": "elsewhere"}),
    ]:
        err = call(method, params)["error"]
        assert err["code"] == -32011 and set(err["data"]) == {"public_message"}
    other = tmp_path / "else" / "project"
    other.mkdir(parents=True)
    with pytest.raises(ReviewError, match="当前项目"):
        ReviewService(other).get(pending["id"])
    assert _service(case).verify(pending["id"], pending["digest"], trust_local=True)["state"] == "verified"
    assert call("decide", action)["result"]["state"] == "approved"
    assert call("export", target)["result"]["sha256"] == pending["patch_sha256"]
    assert call("get", {"id": target["id"]})["result"]["reason"] == "patch_exported"


def test_cli_preview_import_review_and_no_implicit_model_or_execution(case, tmp_path):
    runner = CliRunner()

    def invoke(*args, expected=0):
        run = runner.invoke(app, ["maintain", *map(str, args)])
        assert run.exit_code == expected, (run.exception, run.output)
        return json.loads(run.stdout) if not expected else run.output

    plan = invoke("plan", "--manifest", case)
    assert plan["verification_only"] == ["check.py"]
    assert plan["model_writable"] == ["src/模块 data.txt"]
    candidate = tmp_path / "candidate"
    (candidate / "src").mkdir(parents=True)
    (candidate / "src/模块 data.txt").write_text("fixed")
    propose = ["propose", "--manifest", case, "--task", "fix", "--request-id", "design-1"]
    invoke(*propose, expected=2)
    invoke(*propose, "--candidate", candidate, "--use-model", expected=2)
    pending = invoke(*propose, "--candidate", candidate)
    assert pending["state"] == "pending" and pending["provider_calls"] == 0
    (candidate / "another.py").write_text("ignored?")
    invoke(*propose, "--candidate", candidate, expected=2)
    project = case.parent / "project"
    target = [pending["id"], "--project", project, "--digest", pending["digest"]]
    assert invoke("list", "--project", project)["total"] == 1
    assert invoke("show", pending["id"], "--project", project)["state"] == "pending"
    invoke("verify", *target, expected=2)
    assert invoke("verify", *target, "--trust-local")["state"] == "verified"
    assert invoke("decide", *target, "approve")["state"] == "approved"
    bundle = invoke("export", *target)
    assert bundle["sha256"] == pending["patch_sha256"]
    options = ["recheck", "--manifest", case, "--patch", bundle["path"], "--receipt-sha256", bundle["receipt_sha256"]]
    invoke(*options, expected=2)
    assert invoke(*options, "--trust-local")["state"] == "verified"


def test_cli_offline_demo_stops_for_review_and_will_not_overwrite(tmp_path):
    runner = CliRunner()
    command = ["maintain", "demo", "--directory", str(tmp_path / "example")]
    result = runner.invoke(app, command)
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["source"] == "demo" and data["offline"] and data["model"] == "demo/offline"
    assert data["state"] == "verified" and data["tool_calls"] == 2 and data["provider_calls"] == 3
    assert "key = delivery_id" in (Path(data["project"]) / "inbox.py").read_text()
    assert runner.invoke(app, command).exit_code == 2


def _handoff(case):
    _modify(case, command=["@python", "-I", "-B", "check.py"])
    service = _service(case)
    change = _verified(case)
    target = (change["id"], change["digest"])
    decision = service.decide(*target, "approve", "private review note")
    bundle = service.export(*target)
    assert bundle == service.export(*target)
    payload = Path(bundle["receipt_path"]).read_bytes()
    assert bundle["receipt_sha256"] == hashlib.sha256(payload).hexdigest()
    receipt = json.loads(payload)
    assert receipt["approval_sha256"] == decision["audit_sha256"]
    assert receipt["approval_sha256"] == service.get(change["id"])["approval_sha256"]
    assert not any(
        s.encode() in payload for s in [str(case.parent), "按团队隔离", "do-not-persist", "private review note"]
    )
    return Path(bundle["path"]), bundle["receipt_sha256"]


def test_independent_receipt_uses_own_checkout_and_needs_no_access_to_project_database(case, tmp_path, monkeypatch):
    patch, pin = _handoff(case)
    consumer = tmp_path / "receiver"
    consumer.mkdir()
    manifest = consumer / "receiver.json"
    shutil.copyfile(case, manifest)
    _modify(manifest, workspace="checkout")
    shutil.copytree(case.parent / "project", consumer / "checkout")
    local_patch = consumer / "incoming.patch"
    shutil.copyfile(patch, local_patch)
    shutil.copyfile(patch.with_suffix(".review.json"), local_patch.with_suffix(".review.json"))
    (case.parent / "project" / "check.py").write_text("irrelevant producer change")
    monkeypatch.setenv("RINCODE_HOME", str(consumer / "no-producer-state"))
    result = recheck(manifest, local_patch, pin, trust_local=True)
    assert result["state"] == "verified"
    assert result["checks"]["baseline"]["exit_code"] == 1
    assert result["checks"]["candidate"]["exit_code"] == 0
    assert not (consumer / "no-producer-state").exists()
    assert (consumer / "checkout/src/模块 data.txt").read_text() == "wrong"


@pytest.mark.parametrize(
    "problem",
    [
        "trust",
        "pin",
        "receipt",
        "patch",
        "file_list",
        "injected_command",
        "policy",
        "source",
        "protected",
        "symbolic_link",
        "candidate_hash",
    ],
)
def test_damaged_or_unpinned_handoff_is_blocked_before_running_any_local_code(case, monkeypatch, problem):
    patch, pin = _handoff(case)
    metadata = patch.with_suffix(".review.json")
    monkeypatch.setattr("rincode.maintenance.patches._run_command", lambda *a, **k: pytest.fail("executed"))
    if problem == "pin":
        pin = "0" * 64
    elif problem == "receipt":
        metadata.write_bytes(metadata.read_bytes() + b" ")
    elif problem == "patch":
        patch.write_bytes(patch.read_bytes() + b" ")
    elif problem in {"file_list", "injected_command", "candidate_hash"}:
        raw = json.loads(metadata.read_bytes())
        if problem == "file_list":
            raw["changed_paths"] = ["check.py"]
        elif problem == "injected_command":
            raw["command"] = ["anything"]
        else:
            raw["candidate_sha256"] = "0" * 64
        metadata.write_text(json.dumps(raw, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n")
        pin = hashlib.sha256(metadata.read_bytes()).hexdigest()
    elif problem == "policy":
        _modify(case, failure_exit_code=2)
    elif problem in {"source", "protected"}:
        name = "check.py" if problem == "protected" else "src/模块 data.txt"
        (case.parent / "project" / name).write_text("different on receiver")
    elif problem == "symbolic_link":
        link = patch.with_suffix(".link.patch")
        link.symlink_to(patch)
        shutil.copyfile(metadata, link.with_suffix(".review.json"))
        patch = link
    with pytest.raises(ReviewError):
        recheck(case, patch, pin, trust_local=problem != "trust")


@pytest.mark.parametrize("phase", ["baseline", "candidate"])
def test_verifier_modifying_declared_files_in_disposable_copy_cannot_pass(case, phase):
    check = case.parent / "project" / "check.py"
    mutation = "\nPath('context.md').write_text('changed by checker')\n"
    check.write_text("from pathlib import Path" + mutation + CHECK if phase == "baseline" else CHECK + mutation)
    change = _submit(case)
    result = _service(case).verify(change["id"], change["digest"], trust_local=True)
    assert result["reason"] == f"{phase}_mutated_inputs" and result["state"] == "failed"
    assert result["checks"][phase]["inputs_unchanged"] is False
    assert check.with_name("context.md").read_text() == "available but immutable"


def test_marker_can_cross_stream_boundary_and_fall_before_retained_tail(case):
    command = """import sys
from pathlib import Path
fixed = Path('src/模块 data.txt').read_text() == 'fixed'
stream = sys.stdout.buffer if fixed else sys.stderr.buffer
marker = '修好啦' if fixed else '触发了'
stream.write(b'x' * 65535 + marker.encode() + b'y' * 150000)
sys.exit(0 if fixed else 1)
"""
    (case.parent / "project" / "check.py").write_text(command)
    _modify(case, failure_marker="触发了", success_marker="修好啦")
    assert all(phase["marker_found"] for phase in _verified(case)["checks"].values())


def test_casing_of_manifest_and_root_cannot_create_another_request_on_case_insensitive_volumes(case):
    alias = case.with_name("TASK.JSON")
    if not alias.is_file():
        pytest.skip("filesystem is case-sensitive")
    original = _submit(case)
    assert _submit(alias)["id"] == original["id"]
    assert ReviewService(case.parent / "PROJECT").get(original["id"])["state"] == "pending"
    _modify(case, files=["SRC/模块 data.txt", "check.py", "context.md"], allowed_paths=["SRC/"])
    with pytest.raises(ReviewError, match="拼写"):
        load_inputs(case)


def test_unknown_ids_never_allocate_operation_locks(case):
    service = _service(case)
    with pytest.raises(ReviewError, match="当前项目没有"):
        service.export("0" * 32, "0" * 64)
    assert not list(service.journal.directory.glob("*.lock"))


def test_existing_newer_database_is_not_reinitialized(case):
    database = _service(case).journal.database
    with sqlite3.connect(database) as db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(ReviewError, match="不支持"):
        _service(case)
    with sqlite3.connect(database) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 99


def test_non_owner_cannot_claim_crash_or_change_during_active_verification(case):
    pending = _submit(case)
    service = _service(case)
    target = pending["id"], pending["digest"]
    with service.journal.owner(target[0]):
        active = service.journal.get(target[0])
        service.journal.advance(active, "verifying", "verification_started")
        observer = _service(case)
        assert observer.get(target[0])["state"] == "verifying"
        with pytest.raises(ReviewError, match="正在处理"):
            observer.verify(*target, trust_local=True)
    assert _service(case).get(target[0])["state"] == "interrupted"


def test_project_report_counts_unique_admissions_and_separates_failed_generations(case):
    service = _service(case)
    verified = _verified(case)
    assert _submit(case)["replayed"]

    async def cancelled():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            service.propose(
                load_inputs(case),
                request_id="cancel",
                instruction="sensitive instruction",
                source="model",
                model="my-private-model",
                generate=cancelled,
            )
        )

    async def failed():
        raise GenerationError("cannot generate", provider_calls=3, tool_calls=1)

    with pytest.raises(ReviewError):
        asyncio.run(
            service.propose(
                load_inputs(case),
                request_id="failed",
                instruction="private",
                source="model",
                model="my-private-model",
                generate=failed,
            )
        )
    target = verified["id"], verified["digest"]
    service.decide(*target, "approve", "private note")
    service.export(*target)
    service.export(*target)
    cli = CliRunner()
    cmd = ["maintain", "report", "--project", str(service.journal.project)]
    out = cli.invoke(app, cmd)
    assert out.exit_code == 0
    for private in ("private", "sensitive", "wrong", "按团队隔离", "模块", str(case), verified["id"]):
        assert private not in out.stdout
    result = json.loads(out.stdout)
    assert result["requests"] == 3
    imported = result["by_source"]["import"]
    assert imported["requests"] == 1
    assert imported["reached"] == {
        "proposed": 1,
        "verification_started": 1,
        "verified": 1,
        "approved": 1,
        "exported": 1,
    }
    assert imported["verification_command_ms"]["samples"] == 1
    assert imported["verification_command_ms"]["p95"] > 0
    model = result["by_source"]["model"]
    assert model["current_states"] == {"failed": 1, "interrupted": 1}
    assert model["reached"]["proposed"] == 0
    assert model["verification_command_ms"] == {"samples": 0, "p95": None}
    assert model["calls"]["provider_calls"] == {"known_sum": 3, "unknown_requests": 1}
    latest = json.loads(cli.invoke(app, [*cmd, "--limit", "1"]).stdout)
    assert latest["by_source"]["model"]["current_states"] == {"failed": 1}
    assert cli.invoke(app, [*cmd, "--limit", "0"]).exit_code == 2


def test_report_never_counts_a_corrupt_event_chain(case):
    from rincode.maintenance.report import summarize

    service = _service(case)
    assert summarize(service.journal)["requests"] == 0
    _submit(case)
    with sqlite3.connect(service.journal.database) as db:
        db.execute("UPDATE inbox SET revision=99")
    with pytest.raises(ReviewError, match="完整性"):
        summarize(service.journal)


def test_explicit_model_cli_keeps_hidden_verifier_local_and_replays_without_provider(case, monkeypatch):
    from types import SimpleNamespace

    from rincode.cli import _helpers
    from rincode.providers.base import LLMProvider, LLMResponse, ToolCallRequest

    calls = []

    class FakeModel(LLMProvider):
        def get_default_model(self):
            return "test/local"

        async def chat(self, messages, tools, **kwargs):
            contents = json.dumps(messages, ensure_ascii=False)
            assert "check.py" not in contents and "baseline reproduced" not in contents
            assert "hidden.txt" not in contents and "intentionally not" not in contents
            calls.append(len(messages))
            if len(calls) == 3:
                return LLMResponse(content="修复完成，等待验收")
            args = {"path": "src/模块 data.txt"}
            name = "read_file"
            if len(calls) == 2:
                assert "1|wrong" in contents
                name = "edit_file"
                args.update(start_line=1, end_line=1, new_text="fixed")
            return LLMResponse(
                content=None, tool_calls=[ToolCallRequest(f"call-{len(calls)}", name, args)], finish_reason="tool_calls"
            )

    defaults = SimpleNamespace(model="test/local", max_tool_iterations=5, context_window_tokens=16384)
    config = SimpleNamespace(agents=SimpleNamespace(defaults=defaults), tools=SimpleNamespace(disabled_tools=[]))
    monkeypatch.setattr(_helpers, "load_runtime_config", lambda: config)
    monkeypatch.setattr(_helpers, "make_provider", lambda config: FakeModel())
    command = [
        "maintain",
        "propose",
        "--manifest",
        str(case),
        "--task",
        "修复输入",
        "--request-id",
        "try-once",
        "--use-model",
    ]
    runner = CliRunner()
    run = runner.invoke(app, command)
    assert run.exit_code == 0, (run.output, run.exception)
    record = json.loads(run.stdout)
    assert record["state"] == "pending"
    assert record["edit_mode"] == "lines"
    assert record["provider_calls"] == 3 and record["tool_calls"] == 2
    assert (case.parent / "project/src/模块 data.txt").read_text() == "wrong"
    monkeypatch.setattr(_helpers, "make_provider", lambda config: pytest.fail("duplicate provider"))
    assert json.loads(runner.invoke(app, command).stdout)["replayed"]
    assert runner.invoke(app, [*command, "--edit-mode", "exact"]).exit_code == 2
    assert runner.invoke(app, [*command, "--edit-mode", "invalid"]).exit_code == 2
    assert len(calls) == 3
    assert _service(case).verify(record["id"], record["digest"], trust_local=True)["state"] == "verified"


def test_external_git_diff_is_normalized_but_requires_an_independent_review(case, tmp_path):
    from rincode.maintenance.patches import read_patch_overlay

    overlay = {"src/模块 data.txt": "fixed"}
    original = _submit(case)
    patch = tmp_path / "review.patch"
    exact = original["diff"]
    assert "No newline at end of file" in exact
    patch.write_bytes(exact.encode())
    inputs = load_inputs(case)
    assert read_patch_overlay(inputs, patch) == overlay
    # Default Git short IDs are accepted only when they really prefix the blob IDs.
    index = exact.splitlines()[1]
    old, new = index.split()[1].split("..")
    patch.write_text(exact.replace(index, f"index {old[:7]}..{new[:7]} 100644"), encoding="utf-8")
    assert read_patch_overlay(inputs, patch) == overlay
    runner = CliRunner()
    args = [
        "maintain",
        "propose",
        "--manifest",
        str(case),
        "--task",
        "Review diff",
        "--request-id",
        "independent-patch",
        "--patch",
        str(patch),
    ]
    for extra in (["--use-model"], ["--edit-mode", "lines"], ["--candidate", str(case.parent)]):
        assert runner.invoke(app, args + extra).exit_code == 2
    output = runner.invoke(app, args)
    assert output.exit_code == 0, output.output
    detail = json.loads(output.stdout)
    assert detail["diff"] == exact and detail["patch_sha256"] == original["patch_sha256"]
    assert detail["source"] == "import" and detail["provider_calls"] == 0
    assert detail["state"] == "pending" and detail["checks"] is None and detail["id"] != original["id"]
    assert json.loads(runner.invoke(app, args).stdout)["replayed"]
    target = detail["id"], detail["digest"]
    with pytest.raises(ReviewError):
        _service(case).decide(*target, "approve")
    assert _service(case).verify(*target, trust_local=True)["state"] == "verified"
    assert load_inputs(case).files == inputs.files


@pytest.mark.parametrize(
    "invalid",
    ["unknown", "protected", "duplicate", "binary", "mode", "rename", "wrong_blob", "extra", "overlong", "linked"],
)
def test_external_patch_rejects_unsupported_or_ambiguous_input(case, tmp_path, invalid):
    from rincode.maintenance.patches import read_patch_overlay

    inputs = load_inputs(case)
    valid = _submit(case)["diff"]
    name = "src/模块 data.txt"
    index = valid.splitlines()[1]
    malformed = {
        "unknown": valid.replace(name, "missing"),
        "protected": valid.replace(name, "check.py"),
        "duplicate": valid * 2,
        "binary": valid.replace(index, "GIT binary patch"),
        "mode": valid.replace(index, "old mode 100644\nnew mode 100755"),
        "rename": "diff --git a/old b/new\nsimilarity index 100%\nrename from old\nrename to new\n",
        "wrong_blob": valid.replace(index, "index 1111111..2222222 100644"),
        "extra": valid + "unrelated message\n",
        "overlong": valid + "x" * (192 * 1024),
        "linked": valid,
    }[invalid]
    patch = tmp_path / "change.patch"
    patch.write_bytes(malformed.encode())
    if invalid == "linked":
        link = tmp_path / "link"
        link.symlink_to(patch)
        patch = link
    with pytest.raises(ReviewError):
        read_patch_overlay(inputs, patch)
    assert load_inputs(case).files == inputs.files


def test_real_git_diff_across_two_files_requires_the_selected_base(case, tmp_path):
    from rincode.maintenance.patches import read_patch_overlay

    inputs = load_inputs(case)
    source = inputs.task.workspace
    (source / "src/a.py").write_bytes(b"x = 1\n")
    _modify(case, files=[*inputs.files, "src/a.py"])
    inputs = load_inputs(case)
    checkout = shutil.copytree(source, tmp_path / "other")
    git = shutil.which("git")
    assert git

    def run(*args):
        return subprocess.check_output([git, "-c", "core.quotePath=false", *args], cwd=checkout)

    run("init", "-q")
    run("add", "--", "src")
    (checkout / "src/a.py").write_bytes(b"x = 2\n")
    (checkout / "src/模块 data.txt").write_bytes(b"fixed")
    patch = tmp_path / "changes.patch"
    patch.write_bytes(run("diff", "--full-index", "--no-color", "--", "src"))
    assert read_patch_overlay(inputs, patch) == {"src/a.py": "x = 2\n", "src/模块 data.txt": "fixed"}
    (source / "src/a.py").write_bytes(b"x = 1\n\n# extra input\n")
    with pytest.raises(ReviewError):
        read_patch_overlay(load_inputs(case), patch)
