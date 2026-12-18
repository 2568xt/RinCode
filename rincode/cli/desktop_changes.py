"""Desktop review surface. No user-supplied paths, executable commands or model invocations."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from rincode.maintenance.review import STORAGE_ERRORS, ReviewService
from rincode.maintenance.review_inputs import ReviewError
from rincode.tui_rpc.dispatcher import Dispatcher
from rincode.tui_rpc.errors import ConfigValidationError, InternalError, TurnInProgressError
from rincode.tui_rpc.methods.turn import has_active_turns


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _List(_Params):
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=2**31)
    state: str | None = None


class _Get(_Params):
    id: str = Field(pattern=r"^[a-f0-9]{32}$")


class _Target(_Get):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class _Decision(_Target):
    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=500)


def register_desktop_change_methods(dispatcher: Dispatcher, project: Path) -> None:
    """Bind only to the host project, independently of chat/provider initialization."""
    root = project.resolve(strict=True)

    def execute(params: _Params) -> dict:
        service = ReviewService(root)
        if isinstance(params, _List):
            return service.journal.page(params.limit, params.offset, params.state)
        if isinstance(params, _Decision):
            return service.decide(params.id, params.digest, params.decision, params.note)
        if isinstance(params, _Target):
            return service.export(params.id, params.digest)
        if isinstance(params, _Get):
            return service.get(params.id)
        raise ReviewError("未知的变更操作")

    def bind(name: str, schema: type[_Params]) -> None:
        async def handle(raw: dict) -> dict:
            try:
                params = schema.model_validate(raw)
                if isinstance(params, _Target) and has_active_turns():
                    raise TurnInProgressError(data={"public_message": "请等待当前任务完成后再操作"})
                return await asyncio.to_thread(execute, params)
            except ValidationError:
                raise ConfigValidationError(data={"public_message": "变更参数无效，请刷新后重试"}) from None
            except ReviewError as exc:
                raise ConfigValidationError(data={"public_message": str(exc)}) from None
            except STORAGE_ERRORS:
                raise InternalError(data={"public_message": "无法访问项目变更存储，请检查状态目录"}) from None

        dispatcher.register(f"desktop.changes.{name}", handle)

    bind("list", _List)
    bind("get", _Get)
    bind("decide", _Decision)
    bind("export", _Target)
