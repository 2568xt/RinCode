"""Functional and boundary tests for the workspace locator and offline evaluation."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from typer.testing import CliRunner

from benchmarks.locator.predict import index_tree, tree
from benchmarks.locator.score import metrics, original_paths, validate
from rincode.agent.loop import AgentLoop
from rincode.agent.tools.execution import ToolEffect
from rincode.agent.tools.locate import LocateCodeTool
from rincode.agent.tools.registry import ToolRegistry
from rincode.cli.commands import app
from rincode.locator import workspace
from rincode.locator.ranking import MAX_BYTES, MAX_QUERY, included, index_source, rank, tokens
from rincode.locator.workspace import WorkspaceIndex
from rincode.providers.base import LLMProvider


def make_project(root: Path) -> None:
    (root / "tests").mkdir()
    (root / "worker.py").write_text("class JobRunner:\n    async def cancel_job(self): pass\n")
    (root / "tests/test_worker.py").write_text("JobRunner().cancel_job()\n" * 10)
    (root / "misc.py").write_text("def reschedule(): pass\n")


def test_code_tokens_and_unicode():
    terms = set(tokens("JobRunner.cancel_job() 找到队列"))
    assert {"jobrunner", "job", "runner", "cancel_job", "cancel", "队列"} <= terms
    assert list(tokens("a if def")) == []


def test_definitions_beat_repeated_invocations(tmp_path):
    make_project(tmp_path)
    result = WorkspaceIndex(tmp_path).search("JobRunner.cancel_job hangs")
    assert result.indexed == 3
    first = result.matches[0]
    assert first.path == "worker.py"
    assert (first.line, first.symbol) == (2, "cancel_job")
    assert [h.path for h in result.matches] == ["worker.py", "tests/test_worker.py"]


def test_stable_order_and_reference_rankers():
    data = [index_source(f"{name}.py", b"def render_element(): pass\n") for name in ("zz", "aa")]
    result = rank(data, "render_element", compare=True)
    assert result.bm25 == result.bm25_prior == [h.path for h in result.best] == ["aa.py", "zz.py"]
    assert rank(list(reversed(data)), "render_element", compare=True) == result
    assert not rank(data, "fizzbuzz").best


@pytest.mark.parametrize("query", [r"C:\pkg\tasks.py:21", "from pkg.tasks.foo import bar", "/env/pkg/tasks.py"])
def test_module_and_traceback(query):
    doc = index_source("src/pkg/tasks.py", b"")
    assert rank([doc], query).best[0].path_match


def test_path_boundary():
    doc = index_source("bar.py", b"")
    assert not any(m.path_match for m in rank([doc], "foobar.py").best)
    assert not any(m.path_match for m in rank([doc], "bar.pyi").best)


@pytest.mark.parametrize(
    "path", ["build/code.py", "node_modules/x.py", ".hidden/x.py", "../up.py", "bin/no.pyc", "/wrong.py"]
)
def test_no_noise_or_absolute_paths(path):
    assert not included(path)


@pytest.mark.parametrize("raw", [b"\xff", b"null\0", b"x" * (MAX_BYTES + 1)])
def test_skip_non_text_or_oversized(raw):
    assert index_source("app.py", raw) is None


@pytest.mark.parametrize("query,limit", [(" ", 5), ("a" * (MAX_QUERY + 1), 5), ("job", 0), ("job", 21), ("job", True)])
def test_invalid_parameters(tmp_path, query, limit):
    with pytest.raises(ValueError):
        WorkspaceIndex(tmp_path).search(query, limit)


def test_invalidation_on_rewrite_addition_and_rename(tmp_path):
    make_project(tmp_path)
    idx = WorkspaceIndex(tmp_path)
    initial = idx.search("reschedule")
    assert initial.matches[0].path == "misc.py" and not initial.reused
    assert idx.search("reschedule").reused == 3
    current = tmp_path / "misc.py"
    current.write_text("def reschedule_next(): pass\n")
    edited = idx.search("reschedule_next")
    assert edited.reused == 2 and edited.matches[0].symbol == "reschedule_next"
    current.rename(tmp_path / "new.py")
    renamed = idx.search("reschedule_next")
    assert renamed.indexed == 3 and renamed.reused == 2
    assert renamed.matches[0].path == "new.py"
    assert renamed.matches == WorkspaceIndex(tmp_path).search("reschedule_next").matches


def test_does_not_follow_symlinks_or_execute_project(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    (tmp_path / "external.py").write_text("class External: pass")
    (root / "fake.py").symlink_to(tmp_path / "external.py")
    (root / "another").symlink_to(tmp_path, target_is_directory=True)
    (root / "inert.py").write_text("raise AssertionError('project was executed')\n")
    result = WorkspaceIndex(root).search("External")
    assert not result.matches and result.indexed == 1


@pytest.mark.skipif(not shutil.which("git"), reason="needs a local Git executable")
def test_git_tree_and_workspace_use_same_ranking(tmp_path):
    make_project(tmp_path)

    def git(*args):
        return (
            subprocess.check_output(
                ["git", "-c", "core.hooksPath=/dev/null", *args],
                cwd=tmp_path,
                env={"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
            )
            .decode()
            .strip()
        )

    # Create an unreachable tree in a private fixture. No network, commits or branch changes.
    git("init", "-q")
    (tmp_path / ".gitignore").write_text("ignored.py\n")
    (tmp_path / "ignored.py").write_text("def secret_untracked(): pass\n")
    git("add", "worker.py", "tests/test_worker.py", "misc.py")
    directory = tmp_path / ".git"
    files = tree(directory, git("write-tree"))
    cache = {}
    docs = index_tree(directory, files, cache)
    result = WorkspaceIndex(tmp_path).search("JobRunner")
    assert len(docs) == result.indexed == 3
    assert result.matches == rank(docs, "JobRunner").best
    assert not WorkspaceIndex(tmp_path).search("secret_untracked").matches
    assert len(index_tree(directory, {"worker.py": files["worker.py"]}, cache)) == len(cache) == 1


def test_refresh_interrupt_and_budget(tmp_path, monkeypatch):
    make_project(tmp_path)
    idx = WorkspaceIndex(tmp_path)
    stop = threading.Event()
    stop.set()
    with pytest.raises(InterruptedError):
        idx.search("cancel_job", cancel=stop)
    monkeypatch.setattr(workspace, "_MAX_TOTAL", 2)
    with pytest.raises(ValueError, match="96 MiB"):
        idx.search("cancel_job")
    assert not idx._cache


async def test_real_registry_checks_bounds_and_serializes_results(tmp_path):
    make_project(tmp_path)
    tool = LocateCodeTool(tmp_path)
    registry = ToolRegistry()
    registry.register(tool)
    assert tool.capability.effect == ToolEffect.READ
    outputs = await asyncio.gather(
        *(registry.execute("locate_code", {"query": "JobRunner", "limit": 1}) for _ in range(2))
    )
    assert all(not item.failed and json.loads(item)["matches"][0]["path"] == "worker.py" for item in outputs)
    assert sorted(json.loads(item)["reused"] for item in outputs) == [0, 3]
    assert (await registry.execute("locate_code", {"query": "JobRunner", "limit": 0})).failed
    assert (await registry.execute("locate_code", {"query": "JobRunner", "path": ".."})).failed


class Offline(LLMProvider):
    def get_default_model(self):
        return "offline"

    async def chat(self, *args, **kwargs):
        raise AssertionError("Search must not require an LLM")


@pytest.mark.parametrize("disabled", [None, "grep", "find", "read_file", "list_dir", "locate_code"])
async def test_loop_registration_respects_workspace_policy(tmp_path, disabled):
    loop = AgentLoop(Offline(), tmp_path, disabled_tools=[disabled] if disabled else [])
    try:
        assert loop.tools.has("locate_code") == (disabled is None)
    finally:
        await loop.close()


async def test_restricted_review_keeps_its_explicit_tool_list(tmp_path):
    loop = AgentLoop(Offline(), tmp_path, explicit_tools=())
    try:
        assert not loop.tools.has("locate_code")
    finally:
        await loop.close()


def test_cli_matches_native_and_stdin(tmp_path):
    make_project(tmp_path)
    runner = CliRunner()
    r = runner.invoke(app, ["locate", "-", "--project", str(tmp_path), "--json"], input="cancel_job\n")
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["matches"][0]["line"] == 2
    r = runner.invoke(app, ["locate", "cancel_job", "-C", str(tmp_path), "-n", "1"])
    assert r.exit_code == 0 and "worker.py:2" in r.output
    r = runner.invoke(app, ["locate", "unknown", "-C", str(tmp_path), "-n", "0"])
    assert r.exit_code != 0


def test_old_paths_skip_new_files_and_diff_contents():
    patch = (
        "diff --git a/old.py b/new.py\n--- a/old.py\n+++ b/new.py\n@@ -1 +1 @@\n--- a/fake.py\n"
        "diff --git a/added.py b/added.py\nnew file mode 100644\n--- /dev/null\n+++ b/added.py\n"
    )
    assert original_paths(patch) == {"old.py"}


def test_score_retains_misses_and_checks_duplicates():
    s = metrics(
        [
            {"first_hit": {"bm25": 6, "bm25_prior": 2, "locator": 1}},
            {"first_hit": dict.fromkeys(["bm25", "bm25_prior", "locator"])},
        ]
    )
    assert s["n"] == 2 and s["top5"]["locator"]["percent"] == 50.0
    assert s["top5"]["bm25"]["locator_only"] == 1
    with pytest.raises(ValueError):
        validate({"bm25": ["a.py", "a.py"]})
