"""每次模型请求的估算预算门禁。

Context assembler 负责挑选本轮历史；本模块在每一次 Provider 调用前复核最终
messages、工具 schema 与输出预留的总和。它只使用调用方提供的估算函数，因此不会把
任何估算结果表述为 Provider 的精确计费 token。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Callable, Iterable

TokenEstimator = Callable[[list[dict[str, Any]], list[dict[str, Any]] | None], tuple[int, str]]

_TRUNCATION_MARKER = "\n[Earlier tool output truncated for request budget.]"


@dataclass(frozen=True)
class RequestBudgetEvidence:
    """一次准备的可审计预算证据，所有 token 值均为估算值。"""

    context_window_tokens: int
    reserved_output_tokens: int
    max_prompt_tokens: int
    before_prompt_tokens: int
    after_prompt_tokens: int
    before_source: str
    after_source: str
    mandatory_message_indices: tuple[int, ...]
    dropped_message_indices: tuple[int, ...]
    trimming_actions: tuple[dict[str, Any], ...]
    token_count_is_estimate: bool = True


@dataclass(frozen=True)
class PreparedRequestBudget:
    """可直接传给 Provider 的拷贝及其预算证据。"""

    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] | None
    evidence: RequestBudgetEvidence


class RequestBudgetExceeded(RuntimeError):  # noqa: N818 - public contract name
    """必需请求输入加输出预留仍超过上下文窗口。"""

    def __init__(self, message: str, evidence: RequestBudgetEvidence | None = None) -> None:
        super().__init__(message)
        self.evidence = evidence


def prepare_request_budget(
    *,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    context_window_tokens: int,
    reserved_output_tokens: int,
    estimate_tokens: TokenEstimator,
    required_message_indices: Iterable[int] | None = None,
) -> PreparedRequestBudget:
    """准备不超过窗口的完整请求，或以明确异常拒绝它。

    所有 system/developer 消息、最后一条 user 消息及调用方指定消息均为必需输入，
    不会截断。旧工具结果可先缩短并留下证据；仍超限时按最旧的完整历史块删除，工具
    调用和结果通过同一块移除。函数从不修改传入 messages/tools，也不维护跨请求状态。
    """
    if context_window_tokens <= 0:
        raise ValueError("context_window_tokens must be positive")
    if reserved_output_tokens < 0:
        raise ValueError("reserved_output_tokens must be non-negative")
    max_prompt_tokens = context_window_tokens - reserved_output_tokens
    if max_prompt_tokens <= 0:
        raise RequestBudgetExceeded("reserved output tokens leave no room for the request prompt")

    working_messages = deepcopy(messages)
    working_tools = deepcopy(tools) if tools is not None else None
    _validate_message_shapes(working_messages)
    _raise_on_tool_structure_errors(working_messages)

    mandatory = _mandatory_indices(working_messages, required_message_indices)
    before_tokens, before_source = _estimate(estimate_tokens, working_messages, working_tools)
    actions: list[dict[str, Any]] = []

    current_tokens = before_tokens
    if current_tokens > max_prompt_tokens:
        current_tokens = _shrink_old_tool_outputs(
            working_messages,
            working_tools,
            max_prompt_tokens,
            estimate_tokens,
            mandatory,
            actions,
        )

    active_indices = set(range(len(working_messages)))
    for block in _droppable_blocks(working_messages, mandatory):
        if current_tokens <= max_prompt_tokens:
            break
        active_indices.difference_update(block)
        candidate = _messages_at(working_messages, active_indices)
        current_tokens, _ = _estimate(estimate_tokens, candidate, working_tools)
        actions.append({"kind": "dropped_history_block", "message_indices": tuple(sorted(block))})

    prepared_messages = _messages_at(working_messages, active_indices)
    _raise_on_tool_structure_errors(prepared_messages)
    after_tokens, after_source = _estimate(estimate_tokens, prepared_messages, working_tools)
    dropped = tuple(index for index in range(len(messages)) if index not in active_indices)
    evidence = RequestBudgetEvidence(
        context_window_tokens=context_window_tokens,
        reserved_output_tokens=reserved_output_tokens,
        max_prompt_tokens=max_prompt_tokens,
        before_prompt_tokens=before_tokens,
        after_prompt_tokens=after_tokens,
        before_source=before_source,
        after_source=after_source,
        mandatory_message_indices=tuple(sorted(mandatory)),
        dropped_message_indices=dropped,
        trimming_actions=tuple(actions),
    )
    if after_tokens > max_prompt_tokens:
        raise RequestBudgetExceeded(
            "estimated required request input plus reserved output exceeds the context window",
            evidence,
        )
    return PreparedRequestBudget(prepared_messages, working_tools, evidence)


def _estimate(
    estimator: TokenEstimator,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
) -> tuple[int, str]:
    tokens, source = estimator(messages, tools)
    if not isinstance(tokens, int) or tokens < 0:
        raise ValueError("estimate_tokens must return a non-negative integer token estimate")
    source = str(source or "unknown")
    if (messages or tools) and (tokens == 0 or source == "none"):
        raise RequestBudgetExceeded("cannot verify a non-empty request budget because token estimation is unavailable")
    return tokens, source


def _mandatory_indices(messages: list[dict[str, Any]], required: Iterable[int] | None) -> set[int]:
    mandatory = {index for index, message in enumerate(messages) if message.get("role") in {"system", "developer"}}
    latest_user = next(
        (index for index in range(len(messages) - 1, -1, -1) if messages[index].get("role") == "user"),
        None,
    )
    if latest_user is not None:
        mandatory.add(latest_user)
    for index in required or ():
        if not isinstance(index, int) or index < 0 or index >= len(messages):
            raise ValueError(f"required message index is outside the request: {index!r}")
        mandatory.add(index)
    return mandatory


def _validate_message_shapes(messages: list[dict[str, Any]]) -> None:
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or not isinstance(message.get("role"), str):
            raise ValueError(f"message {index} must be a mapping with a role")


def _tool_structure_errors(messages: list[dict[str, Any]]) -> list[str]:
    open_calls: set[str] = set()
    errors: list[str] = []
    for index, message in enumerate(messages):
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                if isinstance(call, dict) and call.get("id"):
                    call_id = str(call["id"])
                    if call_id in open_calls:
                        errors.append(f"message {index} repeats open tool call {call_id}")
                    open_calls.add(call_id)
        if message.get("role") == "tool":
            call_id = str(message.get("tool_call_id", ""))
            if call_id not in open_calls:
                errors.append(f"tool result {call_id} has no parent assistant tool call")
            else:
                open_calls.remove(call_id)
    if open_calls:
        errors.append(f"assistant tool calls missing results: {sorted(open_calls)}")
    return errors


def _raise_on_tool_structure_errors(messages: list[dict[str, Any]]) -> None:
    errors = _tool_structure_errors(messages)
    if errors:
        raise RequestBudgetExceeded("request has unpaired tool calls/results: " + "; ".join(errors))


def _shrink_old_tool_outputs(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    max_prompt_tokens: int,
    estimator: TokenEstimator,
    mandatory: set[int],
    actions: list[dict[str, Any]],
) -> int:
    current, _ = _estimate(estimator, messages, tools)
    for index, message in enumerate(messages):
        if current <= max_prompt_tokens:
            break
        if index in mandatory or message.get("role") != "tool" or not isinstance(message.get("content"), str):
            continue
        original = message["content"]
        if len(original) <= len(_TRUNCATION_MARKER):
            continue
        message["content"] = _TRUNCATION_MARKER
        shortened, _ = _estimate(estimator, messages, tools)
        if shortened >= current:
            message["content"] = original
            continue
        if shortened <= max_prompt_tokens:
            low, high, best = 0, len(original), 0
            while low <= high:
                middle = (low + high) // 2
                message["content"] = original[:middle] + _TRUNCATION_MARKER
                candidate, _ = _estimate(estimator, messages, tools)
                if candidate <= max_prompt_tokens:
                    best = middle
                    low = middle + 1
                else:
                    high = middle - 1
            message["content"] = original[:best] + _TRUNCATION_MARKER
            current, _ = _estimate(estimator, messages, tools)
        else:
            current = shortened
        actions.append(
            {
                "kind": "shortened_tool_output",
                "message_index": index,
                "original_characters": len(original),
                "retained_characters": max(0, len(message["content"]) - len(_TRUNCATION_MARKER)),
            }
        )
    return current


def _droppable_blocks(messages: list[dict[str, Any]], mandatory: set[int]) -> list[set[int]]:
    """按旧 user turn 分块，并合并跨块的 tool call/result 对。"""
    blocks: list[set[int]] = []
    current: set[int] = set()
    for index, message in enumerate(messages):
        if index in mandatory:
            if current:
                blocks.append(current)
                current = set()
            continue
        if message.get("role") == "user" and current:
            blocks.append(current)
            current = set()
        current.add(index)
    if current:
        blocks.append(current)

    block_for_index = {index: block_index for block_index, block in enumerate(blocks) for index in block}
    parent_for_call: dict[str, int] = {}
    results_for_call: dict[str, list[int]] = {}
    for index, message in enumerate(messages):
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                if isinstance(call, dict) and call.get("id"):
                    parent_for_call[str(call["id"])] = index
        elif message.get("role") == "tool" and message.get("tool_call_id"):
            results_for_call.setdefault(str(message["tool_call_id"]), []).append(index)

    parent = list(range(len(blocks)))
    protected_block: set[int] = set()

    def root(value: int) -> int:
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    def union(left: int, right: int) -> None:
        left, right = root(left), root(right)
        if left != right:
            parent[right] = left

    for call_id, parent_index in parent_for_call.items():
        related = [parent_index, *results_for_call.get(call_id, [])]
        group_ids = {block_for_index[index] for index in related if index in block_for_index}
        if len(group_ids) > 1:
            first, *rest = sorted(group_ids)
            for other in rest:
                union(first, other)
        if any(index in mandatory for index in related):
            protected_block.update(group_ids)

    merged: dict[int, set[int]] = {}
    for index, block in enumerate(blocks):
        merged.setdefault(root(index), set()).update(block)
    result: list[set[int]] = []
    for group_root, block in merged.items():
        related_roots = {root(group_id) for group_id in protected_block}
        if group_root not in related_roots:
            result.append(block)
    return sorted(result, key=lambda block: min(block))


def _messages_at(messages: list[dict[str, Any]], indices: set[int]) -> list[dict[str, Any]]:
    return [message for index, message in enumerate(messages) if index in indices]


__all__ = [
    "PreparedRequestBudget",
    "RequestBudgetEvidence",
    "RequestBudgetExceeded",
    "prepare_request_budget",
]
