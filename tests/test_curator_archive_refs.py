"""Archive references must select current-session history, never archive files."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from rincode.agent.loop import AgentLoop
from rincode.agent.request_budget import RequestBudgetExceeded
from rincode.config.rincode import ContextConfig
from rincode.context_engine.base import AssembledPrefix, AssemblyContext, Segment
from rincode.context_engine.curator import (
    ContextPlan,
    CuratorArchiveStore,
    CuratorAssembler,
    CuratorState,
    ManifestItem,
    TurnContext,
)
from rincode.context_engine.segments.curator import CuratorSegmentBuilder
from rincode.memory_engine.base import TokenBudget
from rincode.providers.base import LLMProvider, LLMResponse, ToolCallRequest
from rincode.spine.message import ChatType, Source
from rincode.spine.turn import Origin, TurnRequest


class _CountingProvider:
    def estimate_prompt_tokens(self, messages, tools=None, model=None):
        content = "".join(str(message.get("content", "")) for message in messages)
        return len(content) + len(str(tools or [])), "character_counter"


class _ArchiveRefDispatchProvider(LLMProvider):
    """受控双 Turn Provider：先归档，再只按持久 ref 建上下文。"""

    def __init__(self) -> None:
        super().__init__(api_key="test")
        self.archive_ref: str | None = None
        self.main_requests: list[list[dict]] = []
        self.ref_only_plan_calls = 0

    async def chat(
        self,
        messages,
        tools=None,
        model=None,
        max_tokens=4096,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    ):
        tool_names = {tool.get("function", {}).get("name") for tool in tools or []}
        if "curator_build_context" not in tool_names:
            self.main_requests.append(deepcopy(messages))
            return LLMResponse(content="main dispatched")

        current = json.loads(messages[1]["content"])["current_user_message"]
        if current == "archive the historical tool exchange":
            if self.archive_ref is None:
                archive_result = next(
                    (message for message in reversed(messages) if message.get("role") == "tool"),
                    None,
                )
                if archive_result is None:
                    return LLMResponse(
                        content=None,
                        tool_calls=[
                            ToolCallRequest(
                                id="archive-history",
                                name="curator_archive_messages",
                                arguments={"message_ids": [0, 1, 2]},
                            )
                        ],
                    )
                self.archive_ref = json.loads(archive_result["content"])["archive_refs"][0]
            return LLMResponse(
                content=None,
                tool_calls=[
                    ToolCallRequest(
                        id="finish-archive-turn",
                        name="curator_build_context",
                        arguments={"include_message_ids": []},
                    )
                ],
            )

        assert current == "dispatch using only the archived reference"
        assert self.archive_ref is not None
        self.ref_only_plan_calls += 1
        return LLMResponse(
            content=None,
            tool_calls=[
                ToolCallRequest(
                    id="build-from-ref",
                    name="curator_build_context",
                    arguments={"include_message_ids": [], "include_archive_refs": [self.archive_ref]},
                )
            ],
        )

    def get_default_model(self) -> str:
        return "archive-ref-test"


def _budget(context_length: int = 2_000, reserved_output: int = 100) -> TokenBudget:
    return TokenBudget(
        context_length=context_length,
        reserved_output=reserved_output,
        reserved_tools=0,
        reserved_system=0,
        available_history=context_length - reserved_output,
    )


def _manifest(messages, refs: dict[int, str] | None = None) -> list[ManifestItem]:
    refs = refs or {}
    return [
        ManifestItem(
            id=index,
            role=message["role"],
            ts=None,
            tokens=1,
            turn_id=0,
            group_id=None,
            snippet=str(message.get("content", "")),
            summary=str(message.get("content", "")),
            archived=index in refs,
            archive_ref=refs.get(index),
        )
        for index, message in enumerate(messages)
    ]


def _state(messages, manifest, *, budget: TokenBudget | None = None) -> CuratorState:
    return CuratorState(
        session_key="tui:current",
        session_messages=messages,
        budget=budget or _budget(),
        turn=TurnContext(current_message="continue"),
        manifest=manifest,
        prefix=AssembledPrefix(
            system_prefix="system",
            user_message={"role": "user", "content": "continue"},
            tool_defs=[],
        ),
    )


def _assembler(context_length: int = 2_000) -> CuratorAssembler:
    return CuratorAssembler(_CountingProvider(), "test", lambda: [], context_length)


def _history_contents(assembled) -> list[str]:
    return [str(message.get("content", "")) for message in assembled.messages[1:-1]]


def test_archive_ref_resolves_to_current_message_with_nearest_user_and_tool_closure(monkeypatch):
    archive_ref = "memory/.curator/archive/2026-09-22/current_2_2.jsonl#2-2"
    messages = [
        {"role": "user", "content": "turn start"},
        {"role": "assistant", "content": "calling tool", "tool_calls": [{"id": "call-1"}]},
        {"role": "tool", "tool_call_id": "call-1", "name": "read_file", "content": "ARCHIVED RESULT"},
        {"role": "assistant", "content": "unrelated same-turn commentary"},
        {"role": "user", "content": "later turn"},
    ]
    state = _state(messages, _manifest(messages, {2: archive_ref}))
    original_messages = deepcopy(messages)
    plan = ContextPlan(include_archive_refs=[archive_ref, archive_ref])
    original_plan = deepcopy(plan)

    def fail_if_opened(*args, **kwargs):
        raise AssertionError("archive resolver must not open an archive file")

    monkeypatch.setattr(Path, "open", fail_if_opened)

    assembled, validation = _assembler().build(state, plan)

    assert validation["ok"] is True
    assert assembled.include_indices == [0, 1, 2]
    assert _history_contents(assembled) == ["turn start", "calling tool", "ARCHIVED RESULT"]
    assert sum(content == "ARCHIVED RESULT" for content in _history_contents(assembled)) == 1
    assert messages == original_messages
    assert plan == original_plan


def test_archive_ref_uses_nearest_user_and_not_whole_turn():
    archive_ref = "memory/.curator/archive/2026-09-22/current_4_4.jsonl#4-4"
    huge_unrelated = "same turn output that must not be selected " * 80
    messages = [
        {"role": "user", "content": "previous user must stay out"},
        {"role": "assistant", "content": "previous answer must stay out"},
        {"role": "user", "content": "nearest user anchor"},
        {"role": "assistant", "content": "selected tool call", "tool_calls": [{"id": "call-2"}]},
        {"role": "tool", "tool_call_id": "call-2", "name": "read_file", "content": "selected result"},
        {"role": "assistant", "content": huge_unrelated},
    ]
    state = _state(messages, _manifest(messages, {4: archive_ref}))

    assembled, validation = _assembler().build(state, ContextPlan(include_archive_refs=[archive_ref]))

    assert validation["ok"] is True
    assert assembled.include_indices == [2, 3, 4]
    assert _history_contents(assembled) == ["nearest user anchor", "selected tool call", "selected result"]


@pytest.mark.parametrize(
    "archive_ref",
    [
        "../other-session.jsonl#0-0",
        "memory/.curator/archive/2026-09-22/other-session_0_0.jsonl#0-0",
    ],
)
def test_unknown_cross_session_or_path_archive_ref_is_rejected_without_archive_io(archive_ref: str, monkeypatch):
    messages = [{"role": "user", "content": "current session"}]
    state = _state(messages, _manifest(messages))

    def fail_if_opened(*args, **kwargs):
        raise AssertionError("archive resolver must not open an archive file")

    monkeypatch.setattr(Path, "open", fail_if_opened)

    validation = _assembler().validate_candidate(state, ContextPlan(include_archive_refs=[archive_ref]))

    assert validation["ok"] is False
    assert validation["retry_allowed"] is True
    assert validation["errors"]


def test_manifest_header_session_key_prevents_safe_filename_collision(tmp_path: Path):
    store = CuratorArchiveStore(tmp_path, ContextConfig())
    messages = [{"role": "user", "content": "first session"}]
    store.build_manifest("tui:a_b", messages)

    # `tui:a_b` and `tui:a:b` both normalize through the legacy filename path.
    assert store.load_relevance("tui:a:b") == {}


def test_archive_ref_is_protected_and_makes_oversized_context_retryable():
    archive_ref = "memory/.curator/archive/2026-09-22/current_0_0.jsonl#0-0"
    required = "ARCHIVED REQUIRED " * 40
    messages = [{"role": "user", "content": required}]
    state = _state(messages, _manifest(messages, {0: archive_ref}), budget=_budget(200, 20))
    plan = ContextPlan(include_archive_refs=[archive_ref])

    assembled, validation = _assembler(200).build(state, plan)
    checked = _assembler(200).validate_candidate(state, plan)

    assert required in _history_contents(assembled)
    assert validation["ok"] is False
    assert checked["ok"] is False
    assert checked["retry_allowed"] is True


def test_archive_required_history_survives_while_non_ref_history_is_trimmed():
    archive_ref = "memory/.curator/archive/2026-09-22/current_0_0.jsonl#0-0"
    required = "ARCHIVED REQUIRED " * 5
    optional = "ordinary later history " * 40
    messages = [
        {"role": "user", "content": required},
        {"role": "user", "content": optional},
    ]
    state = _state(messages, _manifest(messages, {0: archive_ref}), budget=_budget(200, 20))

    assembled, validation = _assembler(200).build(
        state,
        ContextPlan(include_message_ids=[1], include_archive_refs=[archive_ref]),
    )

    assert validation["ok"] is True
    assert required in _history_contents(assembled)
    assert optional not in _history_contents(assembled)


def test_final_segment_guard_keeps_required_archive_history_index(tmp_path: Path):
    required = "ARCHIVED REQUIRED " * 5
    optional = "ordinary later history " * 40
    builder = CuratorSegmentBuilder(
        tmp_path,
        ContextConfig(),
        _CountingProvider(),
        "test",
        200,
        lambda: [],
    )
    ctx = AssemblyContext(
        session_key="tui:current",
        current_message="continue",
        media=None,
        channel=None,
        chat_id=None,
        session_messages=[],
        budget=_budget(200, 20),
        prefix=AssembledPrefix(
            system_prefix="system",
            user_message={"role": "user", "content": "continue"},
            tool_defs=[],
        ),
    )

    guarded = builder._guard_final_segment(
        ctx,
        Segment(
            history=[
                {"role": "user", "content": required},
                {"role": "assistant", "content": optional},
            ],
            meta={"archive_required_history_indices": [0]},
        ),
    )

    assert [message["content"] for message in guarded.history or []] == [required]
    assert guarded.meta["request_budget"]["after_prompt_tokens"] <= 180


def test_final_guard_rejects_oversized_required_archive_tool_result(tmp_path: Path):
    builder = CuratorSegmentBuilder(
        tmp_path,
        ContextConfig(),
        _CountingProvider(),
        "test",
        200,
        lambda: [],
    )
    ctx = AssemblyContext(
        session_key="tui:current",
        current_message="continue",
        media=None,
        channel=None,
        chat_id=None,
        session_messages=[],
        budget=_budget(200, 20),
        prefix=AssembledPrefix(
            system_prefix="system",
            user_message={"role": "user", "content": "continue"},
            tool_defs=[],
        ),
    )
    source = Segment(
        history=[
            {"role": "user", "content": "archived tool request"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "call-archive", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
            },
            {
                "role": "tool",
                "tool_call_id": "call-archive",
                "name": "read_file",
                "content": "REQUIRED ARCHIVED TOOL OUTPUT " * 30,
            },
        ],
        meta={
            "included_archive_refs": ["memory/.curator/archive/2026-09-22/current_2_2.jsonl#2-2"],
            "archive_required_history_indices": [0, 1, 2],
        },
    )

    with pytest.raises(RequestBudgetExceeded):
        builder._guard_final_segment(ctx, source)

    assert source.history[2]["content"] == "REQUIRED ARCHIVED TOOL OUTPUT " * 30
    assert source.meta["included_archive_refs"]


@pytest.mark.asyncio
async def test_agentloop_dispatches_ref_selected_tool_history_to_main_provider(tmp_path: Path):
    provider = _ArchiveRefDispatchProvider()
    loop = AgentLoop(
        provider=provider,
        workspace=tmp_path,
        context_config=ContextConfig(engine="curator", fast_path_threshold=0.0),
    )
    session = loop.sessions.get_or_create("cli:archive-ref-dispatch")
    session.messages.extend(
        [
            {"role": "user", "content": "ARCHIVED ORIGINAL REQUEST"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "archived-call",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": json.dumps({"path": "target.py"})},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "archived-call",
                "name": "read_file",
                "content": "ARCHIVED ORIGINAL TOOL RESULT",
            },
        ]
    )
    loop.sessions.save(session)

    source = Source(channel="cli", chat_id="archive-ref-dispatch", sender_id="user", chat_type=ChatType.DM)
    first = await loop._process_message(
        TurnRequest(origin=Origin.USER, source=source, text="archive the historical tool exchange")
    )
    second = await loop._process_message(
        TurnRequest(origin=Origin.USER, source=source, text="dispatch using only the archived reference")
    )

    assert first is not None and second is not None
    assert provider.archive_ref is not None
    assert provider.ref_only_plan_calls == 1
    assert len(provider.main_requests) == 2
    assert not any(
        message.get("content") == "ARCHIVED ORIGINAL TOOL RESULT" for message in provider.main_requests[0]
    )
    dispatched = provider.main_requests[-1]
    assert [message["role"] for message in dispatched].count("tool") == 1
    assert any(message.get("content") == "ARCHIVED ORIGINAL REQUEST" for message in dispatched)
    assert any(message.get("content") == "ARCHIVED ORIGINAL TOOL RESULT" for message in dispatched)
    tool_parent = next(message for message in dispatched if message.get("role") == "assistant" and message.get("tool_calls"))
    assert tool_parent["tool_calls"][0]["id"] == "archived-call"
    await loop.close()
