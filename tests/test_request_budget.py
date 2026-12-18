"""每次模型请求的上下文预算不变量。"""

from __future__ import annotations

from copy import deepcopy

import pytest

from rincode.agent.request_budget import RequestBudgetExceeded, prepare_request_budget


def _estimate(messages, tools):
    """确定性测试估算器：包含内容、结构与工具 schema。"""
    total = len(str(tools or []))
    for message in messages:
        total += len(str(message.get("content", ""))) + len(str(message.get("tool_calls", []))) + 1
    return total, "test_estimate"


def test_budget_counts_tools_and_output_reserve_without_losing_latest_user():
    messages = [
        {"role": "system", "content": "coding agent"},
        {"role": "user", "content": "old search request"},
        {"role": "assistant", "content": "old answer"},
        {"role": "user", "content": "implement the parser"},
    ]
    tools = [{"type": "function", "function": {"name": "grep", "description": "x" * 40}}]

    prepared = prepare_request_budget(
        messages=messages,
        tools=tools,
        context_window_tokens=205,
        reserved_output_tokens=40,
        estimate_tokens=_estimate,
    )

    assert prepared.evidence.after_prompt_tokens <= 165
    assert prepared.messages[0] == messages[0]
    assert prepared.messages[-1] == messages[-1]
    assert prepared.evidence.dropped_message_indices == (1, 2)
    assert prepared.evidence.token_count_is_estimate is True


@pytest.mark.parametrize(
    "messages, tools",
    [
        ([{"role": "system", "content": "s" * 200}, {"role": "user", "content": "task"}], []),
        ([{"role": "system", "content": "s"}, {"role": "user", "content": "task" * 100}], []),
        (
            [{"role": "system", "content": "s"}, {"role": "user", "content": "task"}],
            [{"type": "function", "function": {"name": "grep", "parameters": "x" * 200}}],
        ),
    ],
)
def test_required_system_latest_user_and_tool_schema_are_rejected_when_too_large(messages, tools):
    with pytest.raises(RequestBudgetExceeded, match="required request input") as exc_info:
        prepare_request_budget(
            messages=messages,
            tools=tools,
            context_window_tokens=80,
            reserved_output_tokens=20,
            estimate_tokens=_estimate,
        )
    assert exc_info.value.evidence is not None


def test_dropping_old_tool_exchange_keeps_call_and_results_paired():
    messages = [
        {"role": "system", "content": "coding agent"},
        {"role": "user", "content": "inspect repository"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "read-1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
                {"id": "grep-1", "type": "function", "function": {"name": "grep", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "read-1", "content": "A" * 60},
        {"role": "tool", "tool_call_id": "grep-1", "content": "B" * 60},
        {"role": "assistant", "content": "I found the parser."},
        {"role": "user", "content": "now apply the fix"},
    ]
    original = deepcopy(messages)

    prepared = prepare_request_budget(
        messages=messages,
        tools=[],
        context_window_tokens=80,
        reserved_output_tokens=20,
        estimate_tokens=_estimate,
    )

    assert messages == original
    assert prepared.messages == [messages[0], messages[-1]]
    assert {action["kind"] for action in prepared.evidence.trimming_actions} >= {
        "shortened_tool_output",
        "dropped_history_block",
    }


def test_noop_preserves_message_content_and_system_cache_prefix():
    messages = [
        {"role": "system", "content": "stable cached prefix\nproject instructions"},
        {"role": "user", "content": "read src/main.py"},
    ]
    original = deepcopy(messages)
    prepared = prepare_request_budget(
        messages=messages,
        tools=[{"type": "function", "function": {"name": "read_file"}}],
        context_window_tokens=1_000,
        reserved_output_tokens=100,
        estimate_tokens=_estimate,
    )

    assert messages == original
    assert prepared.messages == original
    assert prepared.messages[0]["content"] == original[0]["content"]
    assert prepared.evidence.trimming_actions == ()
    assert prepared.evidence.dropped_message_indices == ()


def test_required_user_splits_old_and_recent_history_blocks():
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "old request" * 4},
        {"role": "assistant", "content": "old investigation" * 4},
        {"role": "user", "content": "must retain injected constraint"},
        {"role": "assistant", "content": "recent implementation state"},
        {"role": "user", "content": "latest task"},
    ]

    prepared = prepare_request_budget(
        messages=messages,
        tools=[],
        context_window_tokens=110,
        reserved_output_tokens=20,
        estimate_tokens=_estimate,
        required_message_indices={3},
    )

    assert prepared.evidence.dropped_message_indices == (1, 2)
    assert prepared.messages == [messages[0], messages[3], messages[4], messages[5]]


def test_system_only_request_is_allowed_when_it_fits():
    messages = [{"role": "system", "content": "summarize the finished code review"}]

    prepared = prepare_request_budget(
        messages=messages,
        tools=[],
        context_window_tokens=200,
        reserved_output_tokens=20,
        estimate_tokens=_estimate,
    )

    assert prepared.messages == messages


@pytest.mark.parametrize(
    "estimate_tokens",
    [
        lambda _messages, _tools: (0, "tiktoken"),
        lambda _messages, _tools: (2, "none"),
    ],
)
def test_non_empty_request_with_no_token_estimate_is_rejected(estimate_tokens):
    with pytest.raises(RequestBudgetExceeded, match="token estimation is unavailable"):
        prepare_request_budget(
            messages=[{"role": "system", "content": "s"}, {"role": "user", "content": "task"}],
            tools=[],
            context_window_tokens=200,
            reserved_output_tokens=20,
            estimate_tokens=estimate_tokens,
        )


def test_rejects_an_unfinished_tool_call_instead_of_sending_a_broken_request():
    with pytest.raises(RequestBudgetExceeded, match="unpaired tool"):
        prepare_request_budget(
            messages=[
                {"role": "system", "content": "s"},
                {"role": "user", "content": "inspect"},
                {"role": "assistant", "tool_calls": [{"id": "call-1"}]},
                {"role": "user", "content": "continue"},
            ],
            tools=[],
            context_window_tokens=1_000,
            reserved_output_tokens=100,
            estimate_tokens=_estimate,
        )
