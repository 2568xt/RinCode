"""Runtime-level guarantees: request boundaries, exhaustion, and cancellation."""

from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from rincode.agent.loop import AgentLoop
from rincode.agent.request_budget import RequestBudgetExceeded
from rincode.providers.base import (
    ErrorClassification,
    GenerationSettings,
    LLMProvider,
    LLMResponse,
    StreamDelta,
    ToolCallRequest,
)
from rincode.spine import ChatType, Origin, Source, TurnRequest
from rincode.tracing.semconv import spine_turn_ended
from rincode.tui_rpc.methods.session import session_tasks
from rincode.tui_rpc.methods.turn import turn_cancel
from rincode.tui_rpc.models import MessageCompletePayload
from rincode.tui_rpc.spine import build_tui


class RecordingProvider(LLMProvider):
    def __init__(self, *, fallback=False):
        super().__init__(api_key="test")
        self.generation = GenerationSettings(max_tokens=16)
        self.calls = []
        self.fallback = fallback

    def get_default_model(self):
        return "test/large"

    def estimate_prompt_tokens(self, messages, tools=None, model=None):
        return len(str(messages)) + len(str(tools or [])), "test_char_counter"

    async def chat(self, messages, tools=None, model=None, **kwargs):
        self.calls.append((copy.deepcopy(messages), tools, model, kwargs))
        if self.fallback and model == "test/large":
            return LLMResponse(
                content="unavailable",
                finish_reason="error",
                error_classification=ErrorClassification("unavailable", should_fallback=True),
            )
        return LLMResponse(content="done", usage={"prompt_tokens": 20, "completion_tokens": 1, "total_tokens": 21})

    async def chat_stream(self, messages, tools=None, model=None, **kwargs):
        response = await self.chat(messages, tools, model, **kwargs)
        yield StreamDelta(content=response.content, usage=response.usage, finish_reason=response.finish_reason)


def request():
    return TurnRequest(
        origin=Origin.USER,
        source=Source(channel="tui", chat_id="budget", sender_id="user", chat_type=ChatType.DM),
        text="inspect file",
        conversation="tui:budget",
    )


def stub_edges(loop, monkeypatch):
    monkeypatch.setattr(loop, "_start_executor", AsyncMock())
    monkeypatch.setattr(loop, "_connect_mcp", AsyncMock())


@pytest.mark.parametrize("stream", [False, True])
async def test_final_request_guard_trims_copy_and_reserves_actual_output(tmp_path, stream):
    provider = RecordingProvider()
    loop = AgentLoop(provider, tmp_path, context_window_tokens=400)
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "old"},
        {"role": "assistant", "content": "x" * 800},
        {"role": "user", "content": "keep task"},
    ]
    original = copy.deepcopy(messages)
    try:
        if stream:
            await loop._llm_call_stream(messages, None, "test/large")
        else:
            await loop._chat_with_budget(messages=messages, tools=None, model="test/large")
        sent, tools, model, kwargs = provider.calls[-1]
        assert messages == original
        assert sent[-1] == messages[-1]
        assert kwargs["max_tokens"] == 16
        assert provider.estimate_prompt_tokens(sent, tools)[0] + 16 <= 400
    finally:
        await loop.close()


async def test_fallback_model_gets_its_own_smaller_window(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "rincode.agent.loop.main.resolve_context_window", lambda model, **kw: 1000 if model == "test/large" else 200
    )
    provider = RecordingProvider(fallback=True)
    loop = AgentLoop(provider, tmp_path, context_window_tokens=1000)
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "old"},
        {"role": "assistant", "content": "x" * 300},
        {"role": "user", "content": "task"},
    ]
    try:
        await loop._chat_with_budget(messages=messages, tools=None, model="test/large", fallback_models=["test/small"])
        assert [c[2] for c in provider.calls] == ["test/large", "test/small"]
        assert len(provider.calls[0][0]) == 4
        assert len(provider.calls[1][0]) == 2
        assert provider.estimate_prompt_tokens(provider.calls[1][0])[0] + 16 <= 200
    finally:
        await loop.close()


async def test_oversized_mandatory_input_fails_before_provider(tmp_path):
    provider = RecordingProvider()
    loop = AgentLoop(provider, tmp_path, context_window_tokens=200)
    try:
        with pytest.raises(RequestBudgetExceeded):
            await loop._chat_with_budget(messages=[{"role": "user", "content": "x" * 400}], tools=None, model=None)
        assert provider.calls == []
    finally:
        await loop.close()


async def test_iteration_exhaustion_survives_runtime_scheduler_and_rpc(tmp_path, monkeypatch):
    class RepeatingProvider(RecordingProvider):
        def estimate_prompt_tokens(self, messages, tools=None, model=None):
            return 200, "test_fixed_counter"

        async def chat(self, messages, tools=None, model=None, **kwargs):
            if tools:
                return LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCallRequest(id="read-1", name="read_file", arguments={"path": str(tmp_path / "source.py")})
                    ],
                )
            return LLMResponse(content="Partial work remains.")

    (tmp_path / "source.py").write_text("x = 1\n")
    provider = RepeatingProvider()
    # Base stream adapter carries real tool calls into TuiTurnRunner.
    provider.chat_stream = LLMProvider.chat_stream.__get__(provider)
    loop = AgentLoop(provider, tmp_path, max_iterations=1)
    stub_edges(loop, monkeypatch)
    emitted = []

    class Emitter:
        async def emit(self, key, event):
            emitted.append(event)

    scheduler, hub, turns, submissions, teardown = build_tui(loop, Emitter())
    req = request()
    turns[id(req)] = "turn-1"
    submissions[id(req)] = "submission-1"
    try:
        handle = scheduler.submit(req)
        outcome = await handle.result()
        assert outcome.status == "exhausted"
        assert outcome.stop_reason == "max_iterations"
        assert spine_turn_ended(outcome, 1)["spine.outcome"] == "exhausted"
        complete = next(e for e in emitted if e["type"] == "message.complete")
        payload = MessageCompletePayload.model_validate(complete["payload"])
        assert payload.status == "exhausted"
        assert payload.stop_reason == "max_iterations"
        assert loop.sessions.peek("tui:budget").messages[-1]["content"] == "Partial work remains."
    finally:
        await teardown()
        await loop.close()


async def test_cancelling_main_turn_drains_session_children(tmp_path, monkeypatch):
    loop = AgentLoop(RecordingProvider(), tmp_path)
    stub_edges(loop, monkeypatch)
    entered = asyncio.Event()

    async def wait_forever(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(loop, "_process_message", wait_forever)
    cancel = AsyncMock(return_value=2)
    monkeypatch.setattr(loop.subagents, "cancel_by_session", cancel)
    task = asyncio.create_task(loop.run_turn(request(), AsyncMock(), lambda: [], stream=False))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    cancel.assert_awaited_once_with("tui:budget")
    await loop.close()


async def test_rpc_can_cancel_children_after_parent_completed():
    cancel = AsyncMock(return_value=1)
    assert await turn_cancel({"session_key": "tui:orphan"}, cancel_children=cancel) == {"cancelled": True}
    cancel.assert_awaited_once_with("tui:orphan")


async def test_task_query_is_session_scoped_and_read_only():
    class Manager:
        def list_tasks(self, *, session_key, limit):
            assert session_key == "tui:one" and limit == 5
            return [
                {
                    "task_id": "one",
                    "label": "inspect",
                    "status": "interrupted",
                    "delivery_state": "reconciliation_required",
                    "requires_reconciliation": True,
                    "result": None,
                }
            ]

    result = await session_tasks(
        {"session_key": "tui:one", "limit": 5}, agent_loop_factory=lambda: SimpleNamespace(subagents=Manager())
    )
    assert result["available"] is True
    assert result["tasks"][0]["requires_reconciliation"] is True
    assert await session_tasks({"session_key": "tui:one"}) == {"available": False, "tasks": []}


async def test_recovery_nudge_cannot_displace_latest_real_user(tmp_path):
    from rincode.agent.loop.recovery import POST_TOOL_NUDGE

    provider = RecordingProvider()
    loop = AgentLoop(provider, tmp_path, context_window_tokens=900)
    task = {"role": "user", "content": "Keep this original task."}
    messages = [
        task,
        {"role": "assistant", "content": "x" * 2000},
        {"role": "user", "content": POST_TOOL_NUDGE, "_recovery_synthetic": True},
    ]
    try:
        await loop._chat_with_budget(messages=messages, tools=None, model=None)
        assert task in provider.calls[-1][0]
        assert provider.calls[-1][0][-1]["content"] == POST_TOOL_NUDGE
    finally:
        await loop.close()
