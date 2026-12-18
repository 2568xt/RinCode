"""CLI entry-point for maintainer repair acceptance."""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from pathlib import Path

import typer

from rincode.maintenance.acceptance import (
    MaintenanceConfigError,
    accept_maintenance_task,
    load_task_manifest,
    resolve_report_path,
    write_acceptance_report,
)
from rincode.maintenance.patches import read_patch_overlay
from rincode.maintenance.review import STORAGE_ERRORS, ReviewService
from rincode.maintenance.review_inputs import ReviewError, load_inputs

maintenance_app = typer.Typer(
    name="maintain",
    help="Review and verify repair proposals in disposable local copies.",
    no_args_is_help=True,
)


@maintenance_app.command("accept")
def accept(
    manifest: Path = typer.Option(..., "--manifest", help="Maintainer-owned JSON task manifest."),
    candidate: Path = typer.Option(..., "--candidate", help="Candidate worktree or directory to evaluate."),
    report: Path | None = typer.Option(
        None,
        "--report",
        help="Path for the machine-readable acceptance report.",
    ),
) -> None:
    """Run baseline then candidate and write an independently checkable report."""

    try:
        task = load_task_manifest(manifest)
        output = resolve_report_path(
            report,
            manifest=manifest,
            workspace=task.workspace,
            candidate=candidate,
        )
        result = accept_maintenance_task(task, candidate)
    except MaintenanceConfigError as exc:
        typer.echo(f"invalid maintenance manifest: {exc}", err=True)
        raise typer.Exit(2) from exc

    write_acceptance_report(output, result)
    typer.echo(json.dumps(result, ensure_ascii=False, sort_keys=True))
    raise typer.Exit(0 if result["accepted"] else 1)


@contextmanager
def _boundary():
    try:
        yield
    except ReviewError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from None
    except STORAGE_ERRORS:
        typer.echo("变更存储不可用，请检查本机项目及状态目录", err=True)
        raise typer.Exit(2) from None


def _emit(result: dict) -> None:
    typer.echo(json.dumps(result, ensure_ascii=False, sort_keys=True))
    if result.get("state") == "inconclusive":
        raise typer.Exit(3)
    if result.get("state") in {"failed", "interrupted"}:
        raise typer.Exit(1)


@maintenance_app.command("demo")
def demo(
    directory: Path = typer.Option(..., "--directory", help="New directory for the built-in example."),
    vm_image: str = typer.Option("", "--vm-image", help="可选，使用固定摘要的 Python 镜像，首次可能下载。"),
):
    """离线生成并验收跨团队事件去重修复，停在人工审阅前。"""
    from rincode.maintenance.demo import demo as run_demo

    with _boundary():
        _emit(asyncio.run(run_demo(directory, vm_image=vm_image)))


@maintenance_app.command("plan")
def plan(manifest: Path = typer.Option(..., "--manifest")):
    """预览模型可见范围、测试输入和命令。不调用模型，不执行验收。"""
    with _boundary():
        inputs = load_inputs(manifest)
        _emit(
            {
                "project": str(inputs.task.workspace),
                "command": list(inputs.task.command),
                "vm_image": inputs.vm_image,
                "model_readable": sorted(inputs.visible),
                "model_writable": sorted(inputs.writable),
                "verification_only": sorted(inputs.files.keys() - inputs.visible),
                "base_sha256": inputs.base_sha256,
                "policy_sha256": inputs.policy_sha256,
                "contract_sha256": inputs.contract_sha256,
                "failure_exit_code": inputs.failure_exit_code,
                "failure_marker": inputs.failure_marker,
                "success_marker": inputs.success_marker,
                "verification_runs": inputs.verification_runs,
                "timeout_seconds": inputs.task.timeout_seconds,
            }
        )


@maintenance_app.command("gate")
def gate(
    manifest: Path = typer.Option(..., "--manifest", help="维护者控制的清单，指定 2 到 5 轮验收和两种标记。"),
    patch: Path = typer.Option(..., "--patch", help="基于清单所列旧版文件的 Git diff。"),
    trust_local: bool = typer.Option(False, "--trust-local", help="仅用于已核对且可信的本机代码和测试。"),
    vm_image: str = typer.Option("", "--vm-image", help="确认清单所用的固定 BoxLite 镜像摘要。"),
):
    """独立验收补丁。返回 0 可评审、1 未通过、2 输入或环境错误、3 证据不足。不审批或合并。"""
    from rincode.maintenance.gate import check_patch

    with _boundary():
        _emit(check_patch(manifest, patch, trust_local=trust_local, vm_image=vm_image))


@maintenance_app.command("propose")
def propose(
    manifest: Path = typer.Option(..., "--manifest"),
    request_id: str = typer.Option(..., "--request-id"),
    task: str = typer.Option(..., "--task", "-m"),
    candidate: Path | None = typer.Option(None, "--candidate", help="Import changed files from an external directory."),
    patch: Path | None = typer.Option(None, "--patch", help="导入现有文本文件的标准 Git diff，进入待验收状态。"),
    use_model: bool = typer.Option(
        False, "--use-model", help="允许配置的模型处理任务和清单中的可读源码，可能产生费用。"
    ),
    edit_mode: str | None = typer.Option(
        None, "--edit-mode", help="模型编辑采用已读行号 lines（默认）或唯一文本 exact。"
    ),
):
    """创建待验收补丁。选择候选目录、Git 补丁或配置的模型。"""
    with _boundary():
        if sum((use_model, candidate is not None, patch is not None)) != 1:
            raise ReviewError("请选择 --candidate、--patch 或 --use-model 其中一项")
        if edit_mode is not None and (not use_model or edit_mode not in {"lines", "exact"}):
            raise ReviewError("--edit-mode 仅用于模型提案，可选 lines 或 exact")
        inputs = load_inputs(manifest)
        service = ReviewService(inputs.task.workspace)
        if candidate is not None or patch is not None:
            _emit(
                asyncio.run(
                    service.propose(
                        inputs,
                        request_id=request_id,
                        instruction=task,
                        source="import",
                        overlay=read_patch_overlay(inputs, patch)
                        if patch is not None
                        else inputs.read_overlay(candidate),
                    )
                )
            )
            return
        from rincode.cli._helpers import load_runtime_config, make_provider
        from rincode.maintenance.generation import generate_changes

        config = load_runtime_config()
        defaults = config.agents.defaults
        mode = "exact" if edit_mode == "exact" else "lines"

        async def generate():
            return await generate_changes(
                provider=make_provider(config),
                model=defaults.model,
                instruction=task.strip(),
                files={name: inputs.files[name].decode() for name in sorted(inputs.visible)},
                writable=inputs.writable,
                edit_mode=mode,
                max_iterations=min(12, defaults.max_tool_iterations),
                context_window_tokens=min(32768, defaults.context_window_tokens),
                disabled_tools=tuple(config.tools.disabled_tools),
            )

        _emit(
            asyncio.run(
                service.propose(
                    inputs,
                    request_id=request_id,
                    instruction=task,
                    source="model",
                    model=defaults.model,
                    generate=generate,
                    edit_mode=mode,
                )
            )
        )


@maintenance_app.command("list")
def list_changes(
    project: Path = typer.Option(Path("."), "--project"),
    state: str | None = typer.Option(None, "--state"),
    limit: int = typer.Option(25, "--limit"),
    offset: int = typer.Option(0, "--offset"),
):
    """列出当前项目的变更。"""
    with _boundary():
        _emit(ReviewService(project).journal.page(limit, offset, state))


@maintenance_app.command("report")
def report(
    project: Path = typer.Option(Path("."), "--project"),
    limit: int = typer.Option(100, "--limit", help="按创建顺序取最近 1 至 1000 条不同请求。"),
):
    """分开统计模型、导入及演示变更的验收与交付情况，不输出源码、路径和备注。"""
    from rincode.maintenance.report import summarize

    with _boundary():
        _emit(summarize(ReviewService(project).journal, limit))


@maintenance_app.command("show")
def show(
    change_id: str,
    project: Path = typer.Option(Path("."), "--project"),
    patch_only: bool = typer.Option(False, "--diff", help="Print only the proposed diff for inspection."),
):
    """检查补丁、摘要、验收结果和事件历史。"""
    with _boundary():
        detail = ReviewService(project).get(change_id)
        if patch_only:
            typer.echo(detail["diff"], nl=False)
        else:
            typer.echo(json.dumps(detail, ensure_ascii=False, indent=2))


@maintenance_app.command("verify")
def verify(
    change_id: str,
    digest: str = typer.Option(..., "--digest"),
    project: Path = typer.Option(Path("."), "--project"),
    trust_local: bool = typer.Option(False, "--trust-local", help="已核对并信任验收命令和候选代码，可在本机运行。"),
    vm_image: str = typer.Option("", "--vm-image", help="确认清单所用的固定镜像摘要，在 BoxLite 内独立验收。"),
):
    """对固定输入运行基线测试，再应用补丁并复验。按清单选择本机或虚拟机。"""
    with _boundary():
        _emit(ReviewService(project).verify(change_id, digest, trust_local=trust_local, vm_image=vm_image))


@maintenance_app.command("decide")
def decide(
    change_id: str,
    decision: str = typer.Argument(..., help="approve 或 reject"),
    digest: str = typer.Option(..., "--digest"),
    note: str = typer.Option("", "--note"),
    project: Path = typer.Option(Path("."), "--project"),
):
    """对指定摘要的补丁给出一次审阅决定。"""
    with _boundary():
        _emit(ReviewService(project).decide(change_id, digest, decision, note))


@maintenance_app.command("export")
def export_patch(
    change_id: str,
    digest: str = typer.Option(..., "--digest"),
    project: Path = typer.Option(Path("."), "--project"),
):
    """将已批准补丁导出到项目状态目录，原项目文件不变。"""
    with _boundary():
        _emit(ReviewService(project).export(change_id, digest))


@maintenance_app.command("recheck")
def recheck(
    manifest: Path = typer.Option(..., "--manifest", help="接收方自行维护的可信清单。"),
    patch: Path = typer.Option(..., "--patch", help="与 .review.json 回执同名的补丁。"),
    receipt_sha256: str = typer.Option(..., "--receipt-sha256", help="从可信审阅渠道单独取得的回执摘要。"),
    trust_local: bool = typer.Option(False, "--trust-local", help="确认本机可执行这些代码。"),
    vm_image: str = typer.Option("", "--vm-image", help="确认清单所用的固定镜像摘要，在 BoxLite 内独立复验。"),
):
    """使用独立项目副本和受信清单复验补丁，无需原审阅数据库。"""
    from rincode.maintenance.handoff import recheck as run_recheck

    with _boundary():
        _emit(run_recheck(manifest, patch, receipt_sha256, trust_local=trust_local, vm_image=vm_image))


def register(app: typer.Typer) -> None:
    """Attach ``rincode maintain`` to the public CLI."""

    app.add_typer(maintenance_app, name="maintain")
