"""Controlled providers exercise the real proposal loop, registry, budget, and teardown."""

from __future__ import annotations

import asyncio
import copy
import io
import json
import socket
from types import SimpleNamespace

import httpx
import pytest
from loguru import logger

from rincode.agent.loop import AgentLoop
from rincode.maintenance.generation import GenerationError, ScriptedRepairProvider, generate_changes
from rincode.providers.base import LLMProvider, LLMResponse, ToolCallRequest
from rincode.tracing import config as tracing

SOURCE = "lib/订单.py"
TEST = "tests/test_orders.py"
ORIGINAL = "def follow(cursor):\r\n    return cursor + 2\r\n"
OLD = "cursor + 2"
NEW = "cursor + 1"
FILES = {SOURCE: ORIGINAL, TEST: "assert follow(1) == 2"}
READ = ToolCallRequest("read", "read_file", {"path": SOURCE})
EDIT = ToolCallRequest("edit", "edit_file", {"path": SOURCE, "old_text": OLD, "new_text": NEW})


class Script(LLMProvider):
    def __init__(self, *responses):
        super().__init__()
        self.responses = iter(responses)
        self.calls = []

    def get_default_model(self):
        return "demo/offline"

    async def chat(self, messages, tools, model, **kwargs):
        self.calls.append((copy.deepcopy(messages), copy.deepcopy(tools), model))
        step = next(self.responses)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, LLMResponse):
            return step
        if isinstance(step, str):
            return LLMResponse(content=step)
        return LLMResponse(content=None, tool_calls=step, finish_reason="tool_calls")


async def propose(provider, **overrides):
    params = {
        "provider": provider,
        "model": "demo/offline",
        "files": dict(FILES),
        "writable": frozenset({SOURCE}),
        "instruction": "修复相邻页游标",
    }
    return await generate_changes(**{**params, **overrides})


async def test_demo_runs_offline_without_persisting_source_or_tool_outputs(tmp_path, monkeypatch):
    unexpected = []

    def forbidden(*args, **kwargs):
        unexpected.append(True)
        raise RuntimeError("Unexpected access")

    monkeypatch.setenv("RINCODE_TRACING", "1")
    monkeypatch.setenv("RINCODE_TRACING_DIR", str(tmp_path / "traces"))
    monkeypatch.setattr("rincode.call_efficiency.pricing._fetch_openrouter_models", forbidden)
    monkeypatch.setattr("rincode.utils.helpers.tiktoken.get_encoding", forbidden)
    monkeypatch.setattr("rincode.agent.loop.main.build_executor", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    sink = io.StringIO()
    handle = logger.add(sink)
    files = dict(FILES)
    try:
        result = await propose(ScriptedRepairProvider(SOURCE, OLD, NEW), files=files)
    finally:
        logger.remove(handle)

    assert not unexpected
    assert files == FILES
    assert result.changes == {SOURCE: ORIGINAL.replace(OLD, NEW)}
    assert result.tool_calls == 2
    assert result.provider_calls == 3
    assert "离线" in result.summary
    assert OLD not in sink.getvalue() and NEW not in sink.getvalue()
    assert not (tmp_path / "traces").exists()
    assert tracing.enabled()


async def test_custom_provider_round_trip_via_in_process_transport(monkeypatch):
    """Exercise real SDK serialization and parsing, without a server or credentials."""
    from rincode.providers import custom_provider

    requests = []
    steps = iter([READ, EDIT, None])

    def reply(request):
        requests.append(json.loads(request.content))
        tool = next(steps)
        message = {"role": "assistant", "content": None if tool else "修正游标步长"}
        if tool:
            message["tool_calls"] = [tool.to_openai_tool_call()]
        choice = {"index": 0, "message": message, "finish_reason": "tool_calls" if tool else "stop"}
        return httpx.Response(
            200,
            json={
                "id": "offline",
                "object": "chat.completion",
                "created": 0,
                "model": "demo/offline",
                "choices": [choice],
            },
        )

    sdk = custom_provider.AsyncOpenAI
    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        monkeypatch.setattr(custom_provider, "AsyncOpenAI", lambda **kw: sdk(**kw, http_client=client, max_retries=0))
        result = await propose(custom_provider.CustomProvider())
    assert result.provider_calls == len(requests) == 3
    assert result.tool_calls == 2 and result.summary == "修正游标步长"
    assert result.changes == {SOURCE: ORIGINAL.replace(OLD, NEW)}
    assert [request["messages"][-1].get("tool_call_id") for request in requests] == [None, "read", "edit"]
    for request in requests:
        assert {tool["function"]["name"] for tool in request["tools"]} == {"read_file", "edit_file"}


async def test_transient_retries_count_toward_the_same_budget(monkeypatch):
    monkeypatch.setattr(LLMProvider, "_CHAT_RETRY_DELAYS", (0, 0))
    sequence = (RuntimeError("service unavailable"), [READ], [EDIT], "ok")
    provider = Script(*sequence)
    result = await propose(provider, max_iterations=4)
    assert result.provider_calls == len(provider.calls) == 4
    assert result.tool_calls == 2
    provider = Script(*sequence)
    with pytest.raises(GenerationError) as error:
        await propose(provider, max_iterations=3)
    assert len(provider.calls) == 3
    assert (error.value.provider_calls, error.value.tool_calls) == (3, 2)


async def test_initial_context_contains_only_the_inventory_and_task_then_selected_results(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / SOURCE).parent.mkdir()
    (tmp_path / SOURCE).write_text("unrelated disk data")
    (tmp_path / "TOOLS.md").write_text("unrelated project instructions")
    provider = Script([READ], [EDIT], "已修改")
    result = await propose(provider)
    assert result.summary == "已修改"
    assert len(provider.calls) == 3
    first, _, _ = provider.calls[0]
    assert [msg["role"] for msg in first] == ["system", "user"]
    assert SOURCE in first[0]["content"] and TEST in first[0]["content"]
    assert OLD not in first[0]["content"]
    assert first[-1]["content"] == "修复相邻页游标"
    for messages, tools, model in provider.calls:
        assert {tool["function"]["name"] for tool in tools} == {"read_file", "edit_file"}
        payload = json.dumps(messages, ensure_ascii=False)
        assert TEST in payload and FILES[TEST] not in payload
        assert "unrelated" not in payload and str(tmp_path) not in payload
        assert "rincode-proposal-" not in payload
        assert model == "demo/offline"
    read_result = provider.calls[1][0][-1]
    assert read_result["tool_call_id"] == READ.id
    assert OLD in read_result["content"] and "BEGIN UNTRUSTED" in read_result["content"]
    assert (tmp_path / SOURCE).read_text() == "unrelated disk data"


async def test_read_only_tests_and_sequential_edits_within_a_batch():
    test_read = ToolCallRequest("test", "read_file", {"path": TEST})
    other_edit = ToolCallRequest("other", "edit_file", {"path": SOURCE, "old_text": NEW, "new_text": "cursor"})
    provider = Script([READ, test_read], [EDIT, other_edit], "ok")
    result = await propose(provider)
    assert FILES[TEST] in provider.calls[1][0][-1]["content"]
    assert result.changes == {SOURCE: ORIGINAL.replace(OLD, "cursor")}
    assert result.tool_calls == 4


async def test_read_file_paginates_without_splitting_unicode_characters():
    next_page = ToolCallRequest("next", "read_file", {"path": SOURCE, "offset": 8192})
    provider = Script([READ], [next_page], [EDIT], "ok")
    await propose(provider, files={SOURCE: "中" * 8192 + ORIGINAL}, context_window_tokens=65536)
    first, second = [messages[-1]["content"] for messages, _, _ in provider.calls[1:3]]
    assert '"next_offset": 8192' in first and OLD not in first
    assert '"next_offset": null' in second and OLD in second


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("read_file", {"path": "../source.py"}),
        ("read_file", {"path": "/source.py"}),
        ("read_file", {"path": "other.py"}),
        ("read_file", {"path": SOURCE, "offset": -1}),
        ("edit_file", {"path": TEST, "old_text": "2", "new_text": "3"}),
        ("edit_file", {"path": SOURCE, "old_text": "", "new_text": "x"}),
        ("edit_file", {"path": SOURCE, "old_text": NEW, "new_text": "x\x00"}),
        ("edit_file", {"path": SOURCE, "old_text": NEW, "new_text": "x" * 262144}),
        ("edit_file", {"path": SOURCE, "old_text": NEW, "new_text": "x", "replace_all": True}),
        ("write_file", {}),
        ("skill_read", {}),
        ("exec", {}),
        ("spawn", {}),
        ("tool_call", {}),
        ("mcp_search", {}),
        ("web_fetch", {}),
    ],
)
async def test_rejected_calls_discard_previous_edits_and_stop_the_turn(name, args):
    files = dict(FILES)
    provider = Script([READ], [EDIT, ToolCallRequest("bad", name, args), EDIT], "ok")
    with pytest.raises(GenerationError, match="工具调用失败") as error:
        await propose(provider, files=files)
    assert len(provider.calls) == 2
    assert (error.value.provider_calls, error.value.tool_calls) == (2, 3)
    assert files == FILES


@pytest.mark.parametrize(("text", "old"), [("aaa", "aa"), ("ab a", "a"), ("abc", "d"), ("x y", "x  y")])
async def test_exact_unique_match_is_required(text, old):
    with pytest.raises(GenerationError, match="工具调用失败"):
        await propose(ScriptedRepairProvider(SOURCE, old, "done"), files={SOURCE: text})


@pytest.mark.parametrize("tool", ["read_file", "edit_file"])
async def test_disabled_tools_are_respected_before_provider_dispatch(tool):
    provider = Script("ok")
    with pytest.raises(GenerationError, match="已禁用"):
        await propose(provider, disabled_tools=(tool,))
    assert not provider.calls


@pytest.mark.parametrize(
    "options",
    [
        {"writable": frozenset({"missing.py"})},
        {"files": {SOURCE: "example\x00"}},
        {"files": {SOURCE: "字" * 90000}},
        {"files": {SOURCE: "ok", "../other": ""}},
        {"files": {SOURCE: "ok", "dir/./other": ""}},
        {"files": {SOURCE: "ok", "/abs": ""}},
        {"files": {SOURCE: "ok", "other\\x": ""}},
        {"max_iterations": 0},
        {"max_iterations": 65},
        {"timeout_seconds": float("nan")},
        {"timeout_seconds": float("inf")},
        {"timeout_seconds": 0},
        {"instruction": "  "},
        {"instruction": "x" * 16001},
    ],
)
async def test_invalid_policy_never_calls_the_provider(options):
    provider = Script("ok")
    with pytest.raises(GenerationError) as error:
        await propose(provider, **options)
    assert not provider.calls
    assert (error.value.provider_calls, error.value.tool_calls) == (0, 0)


async def test_context_budget_prevents_oversized_provider_dispatch():
    provider = Script("ok")
    with pytest.raises(GenerationError, match="上下文") as error:
        await propose(provider, context_window_tokens=4100)
    assert not provider.calls
    assert (error.value.provider_calls, error.value.tool_calls) == (0, 0)


async def test_exhaustion_discards_changes_and_avoids_extra_synthesis_request():
    provider = Script([READ], [EDIT], "ok")
    with pytest.raises(GenerationError, match="迭代预算") as error:
        await propose(provider, max_iterations=2)
    assert len(provider.calls) == 2
    assert (error.value.provider_calls, error.value.tool_calls) == (2, 2)


@pytest.mark.parametrize(
    "response",
    [
        RuntimeError("do-not-expose"),
        LLMResponse(content="do-not-expose", finish_reason="error"),
        LLMResponse(content="do-not-expose", finish_reason="length"),
        LLMResponse(content="do-not-expose", finish_reason="tool_calls"),
        [READ] * 17,
    ],
)
async def test_provider_failure_does_not_leak_response_or_accept_partial_work(response, monkeypatch):
    monkeypatch.setenv("RINCODE_TRACING", "1")
    provider = Script([READ], [EDIT], response)
    sink = io.StringIO()
    handle = logger.add(sink)
    try:
        with pytest.raises(GenerationError) as exc:
            await propose(provider)
    finally:
        logger.remove(handle)
    assert "do-not-expose" not in str(exc.value) + sink.getvalue()
    assert (exc.value.provider_calls, exc.value.tool_calls) == (3, 2)
    assert tracing.enabled()


async def test_claims_without_changes_are_rejected():
    with pytest.raises(GenerationError, match="未生成有效修改"):
        await propose(Script("一切正常"))


@pytest.mark.parametrize("cancel", [True, False])
async def test_deadline_or_cancellation_closes_loop_and_restores_tracing(monkeypatch, cancel):
    monkeypatch.setenv("RINCODE_TRACING", "1")
    started = asyncio.Event()
    state = []
    original_close = AgentLoop.close

    async def record_close(self):
        await original_close(self)
        state.append((self._closed, self.workspace))

    class Waiting(Script):
        async def chat(self, **kwargs):
            assert not tracing.enabled()
            started.set()
            await asyncio.Event().wait()

    async def run():
        try:
            await propose(Waiting(), timeout_seconds=2 if cancel else 0.1)
        finally:
            assert tracing.enabled()

    monkeypatch.setattr(AgentLoop, "close", record_close)
    task = asyncio.create_task(run())
    await asyncio.wait_for(started.wait(), timeout=2)
    assert tracing.enabled()
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(GenerationError, match="超时") as error:
            await task
        assert (error.value.provider_calls, error.value.tool_calls) == (1, 0)
    assert len(state) == 1 and state[0][0] and not state[0][1].exists()


async def test_explicit_empty_toolset_cannot_gain_default_or_dynamic_tools(tmp_path):
    loop = AgentLoop(Script(), tmp_path, explicit_tools=())
    try:
        await loop._start_executor()
        assert loop._executor is None
        assert loop.tools.get_definitions() == []
    finally:
        await loop.close()
    for extras in [
        {"mcp_servers": {"x": {}}},
        {"plugin_tools": [object()]},
        {"tool_search_config": SimpleNamespace(enabled=True)},
    ]:
        with pytest.raises(ValueError, match="explicit_tools"):
            AgentLoop(Script(), tmp_path, explicit_tools=(), **extras)


async def test_named_python_method_is_complete_without_escaping_and_start_is_still_available():
    body = (
        "class Unrelated:\r\n    def run(self):\r\n        return 'the decoy'\r\n"
        + "# long prefix\r\n" * 900
        + 'class Orders:\r\n    async def run(self):\r\n        label = "北\\t京"\r\n        return cursor + 2\r\n'
        + "# later code\r\n" * 500
    )
    start = ToolCallRequest("start", "read_file", {"path": SOURCE, "offset": 0})
    provider = Script([READ], [start], [EDIT], "ok")
    await propose(
        provider, instruction="请修复 Orders.run 的翻页问题", files={SOURCE: body}, context_window_tokens=65536
    )
    focused, first = [step[0][-1]["content"] for step in provider.calls[1:3]]
    assert 'label = "北\\t京"\r\n' in focused and "|        return cursor + 2" in focused
    assert "the decoy" not in focused and "later code" not in focused
    assert "the decoy" in first and OLD not in first
    assert f'"offset": {body.index("    async def")}' in focused
    assert f'"next_offset": {body.index("# later code")}' in focused


@pytest.mark.parametrize("extra", ["def invalid(:", "class Another:\n    def run(self):\n        pass"])
async def test_bad_syntax_or_ambiguous_unqualified_method_falls_back_to_first_page(extra):
    provider = Script([READ], [EDIT], "ok")
    body = "# first page\n" * 700 + "class A:\n    def run(self):\n        return cursor + 2\n" + extra
    await propose(provider, instruction="调整 run", files={SOURCE: body})
    assert '"offset": 0' in provider.calls[1][0][-1]["content"]


async def test_exact_match_can_be_corrected_twice_without_changing_original_or_expanding_toolset():
    missing = ToolCallRequest("miss", "edit_file", {"path": SOURCE, "old_text": "cursor + 3", "new_text": NEW})
    ambiguous = ToolCallRequest("miss2", "edit_file", {"path": SOURCE, "old_text": " ", "new_text": "  "})
    provider = Script([READ], [missing], [ambiguous], [EDIT], "done")
    result = await propose(provider)
    assert "No exact match" in provider.calls[2][0][-1]["content"]
    assert "Multiple matches" in provider.calls[3][0][-1]["content"]
    assert result.changes == {SOURCE: ORIGINAL.replace(OLD, NEW)}
    assert (result.tool_calls, result.provider_calls) == (4, 5)
    assert FILES[SOURCE] == ORIGINAL


async def test_open_match_miss_cannot_hide_unauthorized_calls_or_be_resolved_in_another_file():
    missing = ToolCallRequest("miss", "edit_file", {"path": TEST, "old_text": "unknown", "new_text": NEW})
    for steps in [
        [[READ], [missing], [EDIT], "done"],
        [[READ], [missing], [missing], [missing], [EDIT], "done"],
        [[READ], [missing], [ToolCallRequest("bad", "edit_file", {"path": "other", "old_text": OLD, "new_text": NEW})]],
    ]:
        provider = Script(*steps)
        with pytest.raises(GenerationError, match="工具调用失败"):
            await propose(provider, writable=frozenset(FILES))
        assert len(provider.calls) <= 4


def _lines(start, end, replacement):
    return ToolCallRequest(
        f"lines-{start}-{end}",
        "edit_file",
        {"path": SOURCE, "start_line": start, "end_line": end, "new_text": replacement},
    )


async def test_numbered_edits_only_touch_complete_lines_in_reverse_order_and_preserve_crlf_and_eof():
    provider = Script([READ], [_lines(3, 3, "final\n"), _lines(1, 2, "first\nagain\n")], "done")
    result = await propose(provider, edit_mode="lines", files={SOURCE: "duplicate\r\nduplicate\r\nduplicate"})
    assert "1|duplicate\r\n2|duplicate\r\n3|duplicate" in provider.calls[1][0][-1]["content"]
    assert result.changes == {SOURCE: "first\r\nagain\r\nfinal"}


@pytest.mark.parametrize(
    "ops",
    [
        [[_lines(1, 1, "unread")]],
        [[READ], [_lines(1, 1, "replacement"), _lines(2, 2, "stale")]],
        [[READ], [_lines(1, 2, "replacement"), _lines(1, 1, "overlap")]],
        [[READ], [_lines(2, 1, "reversed")]],
        [[READ], [_lines(1, 4, "out of bounds")]],
        [[READ], [ToolCallRequest("bad", "edit_file", {"path": SOURCE, "start_line": 1, "new_text": "x"})]],
        [
            [READ],
            [
                ToolCallRequest(
                    "bad",
                    "edit_file",
                    {"path": SOURCE, "start_line": 1, "end_line": 1, "old_text": "def", "new_text": "fake"},
                )
            ],
        ],
    ],
)
async def test_unread_stale_or_malformed_line_edits_do_not_emit_partial_work(ops):
    with pytest.raises(GenerationError, match="工具调用失败"):
        await propose(Script(*ops, "summary"), edit_mode="lines")


async def test_partial_line_or_gap_between_disjoint_reads_is_never_editable_as_a_whole():
    for text, first, last, offset in [
        ("a" * 8193, 1, 1, 8192),
        ("a\n" * 180, 159, 170, 336),
    ]:
        follow = ToolCallRequest("next", "read_file", {"path": SOURCE, "offset": offset})
        with pytest.raises(GenerationError, match="工具调用失败"):
            await propose(
                Script([READ], [follow], [_lines(first, last, "change")], "summary"),
                edit_mode="lines",
                files={SOURCE: text},
            )


async def test_explicit_reread_after_line_insert_updates_numbering_for_following_edits():
    provider = Script([READ], [_lines(1, 1, "a\nb")], [READ], [_lines(3, 3, "")], "done")
    result = await propose(provider, edit_mode="lines", files={SOURCE: "changed\nremoved\nkept\n"})
    assert result.changes[SOURCE] == "a\nb\nkept\n"


async def test_invalid_python_edit_does_not_change_snapshot_and_can_be_corrected_without_execution():
    bad = _lines(2, 2, "    return (")
    good = _lines(2, 2, "    return cursor + 1")
    provider = Script([READ], [bad], [READ], [good], "fixed")
    result = await propose(provider, edit_mode="lines")
    assert result.changes == {SOURCE: ORIGINAL.replace(OLD, NEW)}
    assert "syntax error at line 2" in provider.calls[2][0][-1]["content"]
    assert OLD in provider.calls[3][0][-1]["content"]
    assert (result.tool_calls, result.provider_calls) == (4, 5)


@pytest.mark.parametrize(
    ("mode", "tool", "expected"),
    [
        ("exact", EDIT, {"path", "old_text", "new_text"}),
        ("lines", _lines(2, 2, "    return cursor + 1"), {"path", "start_line", "end_line", "new_text"}),
    ],
)
async def test_explicit_edit_contract_and_no_cross_mode_argument_fallback(mode, tool, expected):
    provider = Script([READ], [tool], "done")
    await propose(provider, edit_mode=mode)
    schema = next(t["function"]["parameters"] for t in provider.calls[0][1] if t["function"]["name"] == "edit_file")
    assert set(schema["properties"]) == set(schema["required"]) == expected
    assert not schema["additionalProperties"]
    with pytest.raises(GenerationError) as exc:
        await propose(Script([READ], [tool], "done"), edit_mode="lines" if mode == "exact" else "exact")
    assert exc.value.reason == "generation_tool_rejected"


async def test_syntax_failure_is_atomic_and_can_never_be_reported_as_a_patch():
    with pytest.raises(GenerationError) as exc:
        await propose(
            Script([READ], [_lines(2, 2, "    return cursor + 1")], [READ], [_lines(2, 2, "    return (")], "done"),
            edit_mode="lines",
        )
    assert exc.value.reason == "generation_invalid_edit"
    assert (exc.value.tool_calls, exc.value.provider_calls) == (4, 5)


async def test_output_limit_is_reported_without_returning_content():
    with pytest.raises(GenerationError) as exc:
        await propose(Script(LLMResponse(content="private fragment", finish_reason="length")))
    assert exc.value.reason == "generation_output_limit"
    assert "private fragment" not in str(exc.value)
