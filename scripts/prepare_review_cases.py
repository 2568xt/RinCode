"""Project historical RinCode bugs into fresh, reviewable tasks without running a model.

Run from a full checkout with the editable dev environment and ripgrep installed:
    uv run python scripts/prepare_review_cases.py --directory /path/to/new-directory
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/review"
WORKING_BASE = "8273078176e35764879b7394b7bd8d528932c368"
FILESYSTEM = "rincode/agent/tools/filesystem.py"


@dataclass(frozen=True)
class Case:
    name: str
    fix: str | None
    source: str
    selector: str
    count: int
    failures: dict[str, int]
    issue: str


CASES = (
    Case(
        "grep",
        "431e0d1e5e052b951bfdb55261f9317b709c6ba3",
        "rincode/agent/tools/file_search.py",
        "tests/test_search_tools.py::test_grep_preserves_absolute_paths_in_content",
        4,
        {"test_grep_preserves_absolute_paths_in_content": 4},
        "GrepTool._run_rg 返回的源码和上下文会丢失绝对路径。搜索目录和单个文件时，"
        "匹配行都应显示为“相对文件名:行号:原文”，上下文行显示为“相对文件名-行号-原文”。"
        "原文里的工作区路径、文件本身路径、同前缀的相邻目录和重复出现的路径都要原样保留。"
        "不带上下文或各带一行上下文时应一致，不能禁用 ripgrep。",
    ),
    Case(
        "pagination",
        "cee90715c51049b61f019e729e603f6d0cfcfde0",
        FILESYSTEM,
        "tests/test_read_file_pagination.py",
        5,
        {
            "test_oversized_line_reports_limit_instead_of_empty_page": 2,
            "test_page_before_oversized_line_can_continue": 1,
            "test_numbered_line_exactly_at_character_limit_is_readable": 1,
        },
        "ReadFileTool.execute 从超长行开始阅读时会返回空页并反复提示相同 offset。"
        "正文上限 128000 个字符，含行号与行间换行，恰好达到上限的完整行必须能读。"
        "如果本页首行就放不下，请返回以 Error: 开头的错误，包含 line 加实际行号、128000 和 exec 分块查看建议，"
        "不要出现 Showing lines。只有后面还有行时才给出下一行的 offset=N。"
        "超长行之前的正常页仍应给出指向它的续读位置，保留普通 limit 分页、原行号及文件末尾提示。",
    ),
    Case(
        "whitespace",
        "ccf3d0535f2b69cd6cadb11be76a758cbc15d741",
        FILESYSTEM,
        "tests/test_edit_file_regression.py",
        9,
        {
            "test_whitespace_match_edits_located_line_only": 4,
            "test_replace_all_handles_distinct_whitespace_without_editing_comment": 1,
        },
        "EditFileTool.execute 与 _find_match 在容忍缩进或尾随空白时会误改前面的同名注释，"
        "批量替换还会漏掉空白不同的匹配。精确匹配始终优先，找不到才允许逐行忽略首尾空白。"
        "只替换匹配到的完整行段，保留其他文本、LF 或 CRLF 风格和文件末尾是否换行。"
        "多个匹配且 replace_all=False 时需提示 appears N times 并保持文件不变，重叠的多行候选也计数。"
        "replace_all=True 时从左到右处理所有不重叠匹配。保留成功提示 Successfully edited。",
    ),
    Case(
        "catalog",
        None,
        "rincode/call_efficiency/model_catalog_cache.py",
        "check.py",
        4,
        {
            "test_invalid_envelope_is_a_cache_miss": 1,
            "test_threaded_writers_publish_two_complete_snapshots": 1,
            "test_rename_error_keeps_previous_cache_and_cleans_scratch": 1,
        },
        "模型目录缓存的 load 遇到 JSON 数组这样的无效根对象会抛异常，应该和缓存未命中一样返回 None。"
        "同一进程的两个线程同时调用 save 时会争用临时文件。两次写入必须各自准备完整的独立文件，"
        "能同时进入 os.replace 并分别成功发布，最终读到其中一份完整快照。"
        "替换失败时不应抛出异常或损坏上一份缓存，成功和失败都不能残留临时文件。"
        "保持缓存格式以及 load 返回模型表与时间戳的约定。",
    ),
)


# Optional SDK case, kept separate from the four original diagnostics.
FEISHU = Case(
    "feishu",
    None,
    "rincode/channels/adapters/feishu/channel.py",
    "tests/test_channels_feishu.py::test_sync_bridge_coroutine_ownership",
    6,
    {"test_sync_bridge_coroutine_ownership": 2},
    "FeishuChannel._on_message_sync 有一个关停竞态。主循环可能在 is_running 检查后关闭，"
    "导致 asyncio.run_coroutine_threadsafe 抛出 RuntimeError，消息协程无人接收。"
    "投递失败时要释放未交付的协程。如果此时主循环已经关闭，安静返回。"
    "若主循环仍开放，原样抛出调度异常。正常情况下只调度一次并由主循环负责协程，"
    "通道已停、主循环不存在或未运行时不要调度。保持同步回调签名，不改其他功能。",
)


def _git(*args: str) -> bytes:
    git = shutil.which("git")
    if not git:
        raise RuntimeError("需要本机 Git")
    env = {
        "PATH": os.defpath,
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    result = subprocess.run([git, *args], cwd=ROOT, capture_output=True, env=env, timeout=15)
    if result.returncode:
        raise RuntimeError(f"缺少本地历史对象 {args[-1]}，请使用包含这些提交的完整仓库")
    return result.stdout


def _json(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def prepare(directory: Path, *, case_id: str | None = None, omit_reference: bool = False) -> dict:
    if directory.exists() or directory.is_symlink():
        raise FileExistsError(f"请指定不存在的新目录，已有内容保持不变：{directory}")
    selected = list(CASES) if case_id is None else [case for case in (*CASES, FEISHU) if case.name == case_id]
    if not selected:
        raise ValueError("未知的复验任务")
    rg = shutil.which("rg")
    if not rg and any(case.name == "grep" for case in selected):
        raise RuntimeError("grep 验收需要 ripgrep，未在 PATH 找到 rg")
    runner = (FIXTURES / "run_case.py").read_bytes()
    items = []
    # Resolve all pinned blobs before creating an output tree. A shallow
    # checkout should not leave behind a partial case that looks ready.
    outputs: dict[Path, bytes] = {}
    for case in selected:
        base = _git("rev-parse", case.fix + "^").decode().strip() if case.fix else WORKING_BASE
        before = _git("cat-file", "blob", f"{base}:{case.source}")
        test = case.selector.split("::")[0]
        after = None
        if case.fix:
            if not omit_reference:
                after = _git("cat-file", "blob", f"{case.fix}:{case.source}")
            suite = _git("cat-file", "blob", f"{case.fix}:{test}")
        else:
            if not omit_reference:
                after = (ROOT / case.source).read_bytes()
            suite = ((ROOT if case is FEISHU else FIXTURES) / test).read_bytes()
        if after == before:
            raise RuntimeError(f"{case.name} 缺少对应的修复版本")
        instruction = f"请修复 {case.source}。{case.issue}"
        contract = {
            "id": case.name,
            "source": case.source,
            "selector": case.selector,
            "test_count": case.count,
            "expected_failures": case.failures,
            "rg": str(Path(rg).absolute()) if case.name == "grep" else None,
        }
        files = {case.source: before, test: suite, "run_case.py": runner, "contract.json": _json(contract)}
        manifest = {
            "workspace": "project",
            "command": ["@python", "-I", "-B", "run_case.py"],
            "files": list(files),
            "allowed_paths": [case.source],
            "protected_paths": [test, "run_case.py", "contract.json"],
            "failure_exit_code": 1,
            "failure_marker": f"REPRODUCED {case.name} {sum(case.failures.values())}/{case.count}",
            "success_marker": f"VERIFIED {case.name} {case.count}/{case.count}",
        }
        folder = directory / case.name
        for name, data in files.items():
            outputs[folder / "project" / name] = data
        if after is not None:
            outputs[folder / "reference" / case.source] = after
        outputs[folder / "task.json"] = _json(manifest)
        outputs[folder / "instruction.txt"] = (instruction + "\n").encode()
        items.append(
            {
                **contract,
                "instruction": instruction,
                "instruction_sha256": _sha(outputs[folder / "instruction.txt"]),
                "base_commit": base,
                "fix_commit": case.fix,
                "reference_origin": None if omit_reference else "git" if case.fix else "working_tree",
                "base_sha256": _sha(before),
                "reference_sha256": _sha(after) if after is not None else None,
                "test_sha256": _sha(suite),
                "manifest_sha256": _sha(outputs[folder / "task.json"]),
                "project_sha256": {name: _sha(data) for name, data in files.items()},
            }
        )
    index = {"schema": "rincode.review-cases.v1", "cases": items}
    outputs[directory / "index.json"] = _json(index)
    directory.mkdir(parents=True, exist_ok=False)
    for path, data in outputs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as handle:
            handle.write(data)
    return index


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True, help="New directory, must not already exist")
    parser.add_argument("--case", choices=[case.name for case in (*CASES, FEISHU)], help="Prepare just one case")
    parser.add_argument("--omit-reference", action="store_true", help="Do not load or write reference source files")
    args = parser.parse_args()
    try:
        prepare(args.directory, case_id=args.case, omit_reference=args.omit_reference)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        parser.error(str(exc))
    print(args.directory / "index.json")


if __name__ == "__main__":
    main()
