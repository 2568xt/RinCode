"""Frozen source-derived holdout fixtures for maintenance evaluation.

Each fixture is a small, self-contained extraction from the pinned RinCode
baseline, with one injected defect.  They are local exercises, not production
incidents, and are intentionally not wired into the engineering campaign.
"""

from __future__ import annotations

from benchmarks.rincodebench.fixtures.engineering import EngineeringFixture

BASELINE_COMMIT = "8273078176e35764879b7394b7bd8d528932c368"

SOURCE_PROVENANCE: dict[str, dict[str, str]] = {
    "holdout-image-magic-webp": {
        "path": "rincode/utils/helpers.py",
        "commit": BASELINE_COMMIT,
        "function": "detect_image_mime",
        "lines": "18-32",
        "sha256": "2bedda68b5fb57ce88d5164b3dc71ece9519b1826b8f2ad3a33f15e4db897e60",
    },
    "holdout-text-chunk-hard-boundary": {
        "path": "rincode/utils/helpers.py",
        "commit": BASELINE_COMMIT,
        "function": "split_message",
        "lines": "66-96",
        "sha256": "ca1e1b80fc624d81389942318dfea6c68f8c1094f18e1d46a0861eddc15a4822",
    },
    "holdout-memory-args-shape": {
        "path": "rincode/memory_engine/consolidate/consolidator.py",
        "commit": BASELINE_COMMIT,
        "function": "_normalize_save_memory_args",
        "lines": "71-81",
        "sha256": "3ba2bd9a8f9d510b15642d89b5ad59c948ced029d7283e39a32a747a89b7559e",
    },
    "holdout-cache-marker-strip": {
        "path": "rincode/call_efficiency/cache.py",
        "commit": BASELINE_COMMIT,
        "function": "strip_cache_control",
        "lines": "65-87",
        "sha256": "ace5fdb0ce83cffc7bbc983ad57cd98c24ff097874a17c20661f8d49da0b63c6",
    },
    "holdout-history-timestamp-space": {
        "path": "rincode/memory_engine/consolidate/consolidator.py",
        "commit": BASELINE_COMMIT,
        "function": "_parse_history_paragraph_ts_ms",
        "lines": "51-68",
        "sha256": "5b2a0f5a7bd15c8796f953e1ccf1e8ea1792456b20f4b0ab8ca52c8d3f97d9da",
        "contract_adaptation": "Reference requires the closing bracket stated by the holdout contract; the SHA remains the unmodified baseline extraction.",
    },
    "holdout-cron-forward-warning": {
        "path": "rincode/proactive_engine/schedulers/cron/tool.py",
        "commit": BASELINE_COMMIT,
        "function": "resolve_cron_delivery",
        "lines": "54-94; support: DeliveryTarget 31-40, is_ephemeral_channel 43-51",
        "sha256": "cea7dc27f4fdf0d04cd452f8cbad705a8865d471f782b348cbeece6976e092ad",
        "contract_completion": "Holdout v2 makes the skipped-target warning literal visible in both the prompt and public test; the original source SHA remains the baseline extraction.",
    },
}


def fixtures() -> tuple[EngineeringFixture, ...]:
    return (
        EngineeringFixture(
            task_id="holdout-image-magic-webp",
            capability="二进制内容识别",
            prompt="修复 source.py 的 detect_image_mime：只按字节签名识别 PNG、JPEG、GIF87a/GIF89a 和 RIFF 容器中的 WEBP；未知或过短输入返回 None。必须保持函数无文件 I/O。只改 source.py，运行 python test_public.py。",
            source="""def detect_image_mime(data: bytes) -> str | None:\n    if data[:8] == b\"\\x89PNG\\r\\n\\x1a\\n\":\n        return \"image/png\"\n    if data[:3] == b\"\\xff\\xd8\\xff\":\n        return \"image/jpeg\"\n    if data[:6] in (b\"GIF87a\", b\"GIF89a\"):\n        return \"image/gif\"\n    if data[:4] == b\"RIFF\" and data[8:12] == b\"WEBP\":\n        return None\n    return None\n""",
            reference="""def detect_image_mime(data: bytes) -> str | None:\n    if data[:8] == b\"\\x89PNG\\r\\n\\x1a\\n\":\n        return \"image/png\"\n    if data[:3] == b\"\\xff\\xd8\\xff\":\n        return \"image/jpeg\"\n    if data[:6] in (b\"GIF87a\", b\"GIF89a\"):\n        return \"image/gif\"\n    if data[:4] == b\"RIFF\" and data[8:12] == b\"WEBP\":\n        return \"image/webp\"\n    return None\n""",
            public_test="""from source import detect_image_mime\nassert detect_image_mime(b\"\\x89PNG\\r\\n\\x1a\\nextra\") == \"image/png\"\nassert detect_image_mime(b\"GIF89a\") == \"image/gif\"\nassert detect_image_mime(b\"unknown\") is None\n""",
            hidden_test="""from source import detect_image_mime\n\ndef test_webp_requires_both_riff_and_webp_markers():\n    assert detect_image_mime(b\"RIFF0000WEBPpayload\") == \"image/webp\"\n    assert detect_image_mime(b\"RIFF0000NOPEpayload\") is None\n""",
        ),
        EngineeringFixture(
            task_id="holdout-text-chunk-hard-boundary",
            capability="文本分段边界",
            prompt="修复 source.py 的 split_message：空文本返回空列表，短文本原样返回；每段不得超过 max_len，优先在当前窗口内换行、其次空格处分段，续段忽略分隔处前导空白；没有可用分隔符时必须在边界处分段且不能丢失字符。只改 source.py，运行 python test_public.py。",
            source="""def split_message(content: str, max_len: int = 2000) -> list[str]:\n    if not content:\n        return []\n    if len(content) <= max_len:\n        return [content]\n    chunks: list[str] = []\n    while content:\n        if len(content) <= max_len:\n            chunks.append(content)\n            break\n        cut = content[:max_len]\n        pos = cut.rfind(\"\\n\")\n        if pos <= 0:\n            pos = cut.rfind(\" \")\n        if pos <= 0:\n            pos = max_len\n        chunks.append(content[:pos])\n        content = content[pos + 1 :].lstrip()\n    return chunks\n""",
            reference="""def split_message(content: str, max_len: int = 2000) -> list[str]:\n    if not content:\n        return []\n    if len(content) <= max_len:\n        return [content]\n    chunks: list[str] = []\n    while content:\n        if len(content) <= max_len:\n            chunks.append(content)\n            break\n        cut = content[:max_len]\n        pos = cut.rfind(\"\\n\")\n        if pos <= 0:\n            pos = cut.rfind(\" \")\n        if pos <= 0:\n            pos = max_len\n        chunks.append(content[:pos])\n        content = content[pos:].lstrip()\n    return chunks\n""",
            public_test="""from source import split_message\nassert split_message(\"\") == []\nassert split_message(\"short\", 8) == [\"short\"]\nassert split_message(\"alpha beta\", 6) == [\"alpha\", \"beta\"]\n""",
            hidden_test="""from source import split_message\n\ndef test_hard_boundary_preserves_every_character():\n    chunks = split_message(\"abcdefghi\", 3)\n    assert chunks == [\"abc\", \"def\", \"ghi\"]\n    assert all(len(chunk) <= 3 for chunk in chunks)\n\ndef test_newline_wins_over_space():\n    assert split_message(\"aa bb\\ncc\", 6) == [\"aa bb\", \"cc\"]\n""",
        ),
        EngineeringFixture(
            task_id="holdout-memory-args-shape",
            capability="工具参数兼容",
            prompt="修复 source.py 的 normalize_save_memory_args：dict 原样返回；JSON 字符串先解析后按同一规则处理；list 只在首项是 dict 时返回首项；空 list、首项非 dict 和其他类型返回 None。无效 JSON 保持 json.loads 的异常行为。只改 source.py，运行 python test_public.py。",
            source="""import json\nfrom typing import Any\n\ndef normalize_save_memory_args(args: Any) -> dict[str, Any] | None:\n    if isinstance(args, str):\n        args = json.loads(args)\n    if isinstance(args, list):\n        return args[0] if args else None\n    return args if isinstance(args, dict) else None\n""",
            reference="""import json\nfrom typing import Any\n\ndef normalize_save_memory_args(args: Any) -> dict[str, Any] | None:\n    if isinstance(args, str):\n        args = json.loads(args)\n    if isinstance(args, list):\n        return args[0] if args and isinstance(args[0], dict) else None\n    return args if isinstance(args, dict) else None\n""",
            public_test="""from source import normalize_save_memory_args\nassert normalize_save_memory_args({\"summary\": \"x\"}) == {\"summary\": \"x\"}\nassert normalize_save_memory_args('[{\"summary\": \"x\"}]') == {\"summary\": \"x\"}\n""",
            hidden_test="""import json\nimport pytest\nfrom source import normalize_save_memory_args\n\ndef test_rejects_non_mapping_list_heads():\n    assert normalize_save_memory_args([]) is None\n    assert normalize_save_memory_args([\"not-a-mapping\"]) is None\n    assert normalize_save_memory_args((\"x\",)) is None\n\ndef test_invalid_json_is_not_silently_reinterpreted():\n    with pytest.raises(json.JSONDecodeError): normalize_save_memory_args(\"{bad\")\n""",
        ),
        EngineeringFixture(
            task_id="holdout-cache-marker-strip",
            capability="请求缓存标记清理",
            prompt="修复 source.py 的 strip_cache_control：从每个消息 content 列表中的 dict block 删除 cache_control，并从每个 tool dict 删除该字段；保留其余字段、非 dict block 与消息顺序。tools 为 None 时返回 None，函数不得修改输入对象。只改 source.py，运行 python test_public.py。",
            source="""from typing import Any\n\ndef strip_cache_control(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None):\n    new_messages = list(messages)\n    if tools is None:\n        new_tools = None\n    else:\n        new_tools = [{key: value for key, value in tool.items() if key != \"cache_control\"} for tool in tools]\n    return new_messages, new_tools\n""",
            reference="""from typing import Any\n\ndef strip_cache_control(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None):\n    new_messages: list[dict[str, Any]] = []\n    for message in messages:\n        content = message.get(\"content\")\n        if not isinstance(content, list) or not any(\n            isinstance(block, dict) and \"cache_control\" in block for block in content\n        ):\n            new_messages.append(message)\n            continue\n        blocks = [\n            {key: value for key, value in block.items() if key != \"cache_control\"}\n            if isinstance(block, dict)\n            else block\n            for block in content\n        ]\n        new_messages.append({**message, \"content\": blocks})\n    if tools is None:\n        new_tools = None\n    else:\n        new_tools = [{key: value for key, value in tool.items() if key != \"cache_control\"} for tool in tools]\n    return new_messages, new_tools\n""",
            public_test="""from source import strip_cache_control\ntools = [{\"name\": \"search\", \"cache_control\": {\"type\": \"ephemeral\"}}]\nmessages, cleaned_tools = strip_cache_control([], tools)\nassert messages == []\nassert cleaned_tools == [{\"name\": \"search\"}]\nassert \"cache_control\" in tools[0]\n""",
            hidden_test="""from source import strip_cache_control\n\ndef test_strips_message_blocks_without_mutating_inputs():\n    messages = [{\"role\": \"system\", \"content\": [{\"type\": \"text\", \"text\": \"rules\", \"cache_control\": {\"type\": \"ephemeral\"}}, \"tail\"]}]\n    cleaned, tools = strip_cache_control(messages, None)\n    assert tools is None\n    assert cleaned == [{\"role\": \"system\", \"content\": [{\"type\": \"text\", \"text\": \"rules\"}, \"tail\"]}]\n    assert \"cache_control\" in messages[0][\"content\"][0]\n""",
        ),
        EngineeringFixture(
            task_id="holdout-history-timestamp-space",
            capability="历史时间锚定",
            prompt="修复 source.py 的 parse_history_paragraph_ts_ms：只解析段首可带空白的 [YYYY-MM-DDTH:MM] 或 [YYYY-MM-DD H:MM]，按本地时间返回毫秒时间戳；没有合法段首时间戳返回 None。只改 source.py，运行 python test_public.py。",
            source="""import re\nfrom datetime import datetime\n\n_HISTORY_TS_RE = re.compile(r\"^\\s*\\[(\\d{4}-\\d{2}-\\d{2}T\\d{1,2}:\\d{2})\")\n_HISTORY_TS_FORMATS = (\"%Y-%m-%dT%H:%M\",)\n\ndef parse_history_paragraph_ts_ms(paragraph: str) -> int | None:\n    match = _HISTORY_TS_RE.match(paragraph)\n    if not match:\n        return None\n    for fmt in _HISTORY_TS_FORMATS:\n        try:\n            return int(datetime.strptime(match.group(1), fmt).timestamp() * 1000)\n        except ValueError:\n            continue\n    return None\n""",
            reference="""import re\nfrom datetime import datetime\n\n_HISTORY_TS_RE = re.compile(r\"^\\s*\\[(\\d{4}-\\d{2}-\\d{2}[T ]\\d{1,2}:\\d{2})\\]\")\n_HISTORY_TS_FORMATS = (\"%Y-%m-%dT%H:%M\", \"%Y-%m-%d %H:%M\")\n\ndef parse_history_paragraph_ts_ms(paragraph: str) -> int | None:\n    match = _HISTORY_TS_RE.match(paragraph)\n    if not match:\n        return None\n    for fmt in _HISTORY_TS_FORMATS:\n        try:\n            return int(datetime.strptime(match.group(1), fmt).timestamp() * 1000)\n        except ValueError:\n            continue\n    return None\n""",
            public_test="""from datetime import datetime\nfrom source import parse_history_paragraph_ts_ms\nassert parse_history_paragraph_ts_ms(\"[2024-02-03T4:05] event\") == int(datetime(2024, 2, 3, 4, 5).timestamp() * 1000)\nassert parse_history_paragraph_ts_ms(\"not a timestamp\") is None\n""",
            hidden_test="""from datetime import datetime\nfrom source import parse_history_paragraph_ts_ms\n\ndef test_space_separator_and_prefix_rules():\n    expected = int(datetime(2024, 2, 3, 4, 5).timestamp() * 1000)\n    assert parse_history_paragraph_ts_ms(\"  [2024-02-03 4:05] event\") == expected\n    assert parse_history_paragraph_ts_ms(\"text [2024-02-03 4:05]\") is None\n    assert parse_history_paragraph_ts_ms(\"[2024-02-03 4:05 event\") is None\n    assert parse_history_paragraph_ts_ms(\"[2024-02-30 4:05]\") is None\n""",
        ),
        EngineeringFixture(
            task_id="holdout-cron-forward-warning",
            capability="计划任务投递解析",
            prompt='修复 source.py 的 resolve_cron_delivery：已启用的原 channel 直接返回其原 chat_id；未启用 channel 需要按 forward_channels 转发，* 展开全部 enabled_channels，指定名称只保留已启用项。每个转发 channel 仅在 session_manager 有最近 chat_id 时生成目标；缺少最近会话时跳过它，并严格加入 warning `"<target_channel>: no recent session, skipped"`，其中 <target_channel> 是被跳过的转发 channel。无可用转发或无重叠也返回对应 warning，不抛异常。只改 source.py，运行 python test_public.py。',
            source="""from dataclasses import dataclass\n\n@dataclass\nclass DeliveryTarget:\n    channel: str\n    chat_id: str\n\ndef is_ephemeral_channel(channel: str, enabled_channels: set[str]) -> bool:\n    return channel not in enabled_channels\n\ndef resolve_cron_delivery(*, channel: str, chat_id: str, forward_channels: list[str], enabled_channels: set[str], session_manager=None):\n    if not is_ephemeral_channel(channel, enabled_channels):\n        return [DeliveryTarget(channel=channel, chat_id=chat_id)], []\n    if not forward_channels:\n        return [], [f\"{channel}: no forward_channels configured\"]\n    if \"*\" in forward_channels:\n        targets_channels = list(enabled_channels)\n    else:\n        targets_channels = [item for item in forward_channels if item in enabled_channels]\n    if not targets_channels:\n        return [], [f\"{channel}: forward_channels has no overlap with enabled\"]\n    results = []\n    warnings = []\n    for target_channel in targets_channels:\n        recent = session_manager.find_most_recent_chat_id(target_channel) if session_manager is not None else None\n        if recent:\n            results.append(DeliveryTarget(channel=target_channel, chat_id=recent))\n    return results, warnings\n""",
            reference="""from dataclasses import dataclass\n\n@dataclass\nclass DeliveryTarget:\n    channel: str\n    chat_id: str\n\ndef is_ephemeral_channel(channel: str, enabled_channels: set[str]) -> bool:\n    return channel not in enabled_channels\n\ndef resolve_cron_delivery(*, channel: str, chat_id: str, forward_channels: list[str], enabled_channels: set[str], session_manager=None):\n    if not is_ephemeral_channel(channel, enabled_channels):\n        return [DeliveryTarget(channel=channel, chat_id=chat_id)], []\n    if not forward_channels:\n        return [], [f\"{channel}: no forward_channels configured\"]\n    if \"*\" in forward_channels:\n        targets_channels = list(enabled_channels)\n    else:\n        targets_channels = [item for item in forward_channels if item in enabled_channels]\n    if not targets_channels:\n        return [], [f\"{channel}: forward_channels has no overlap with enabled\"]\n    results = []\n    warnings = []\n    for target_channel in targets_channels:\n        recent = session_manager.find_most_recent_chat_id(target_channel) if session_manager is not None else None\n        if recent:\n            results.append(DeliveryTarget(channel=target_channel, chat_id=recent))\n        else:\n            warnings.append(f\"{target_channel}: no recent session, skipped\")\n    return results, warnings\n""",
            public_test="""from source import resolve_cron_delivery\n\nclass Sessions:\n    def find_most_recent_chat_id(self, channel):\n        return {\"slack\": \"s-1\", \"email\": \"e-1\"}.get(channel)\n\nclass PartialSessions:\n    def find_most_recent_chat_id(self, channel):\n        return {\"slack\": \"s-1\"}.get(channel)\n\ntargets, warnings = resolve_cron_delivery(channel=\"cli\", chat_id=\"local\", forward_channels=[\"slack\"], enabled_channels={\"slack\", \"email\"}, session_manager=Sessions())\nassert [(item.channel, item.chat_id) for item in targets] == [(\"slack\", \"s-1\")]\nassert warnings == []\n\ntargets, warnings = resolve_cron_delivery(channel=\"cli\", chat_id=\"local\", forward_channels=[\"slack\", \"email\"], enabled_channels={\"slack\", \"email\"}, session_manager=PartialSessions())\nassert [(item.channel, item.chat_id) for item in targets] == [(\"slack\", \"s-1\")]\nassert warnings == [\"email: no recent session, skipped\"]\n""",
            hidden_test="""from source import resolve_cron_delivery\n\nclass Sessions:\n    def find_most_recent_chat_id(self, channel):\n        return {\"slack\": \"s-1\"}.get(channel)\n\ndef test_missing_recent_session_is_observable_warning():\n    targets, warnings = resolve_cron_delivery(channel=\"cli\", chat_id=\"local\", forward_channels=[\"slack\", \"email\"], enabled_channels={\"slack\", \"email\"}, session_manager=Sessions())\n    assert [(item.channel, item.chat_id) for item in targets] == [(\"slack\", \"s-1\")]\n    assert warnings == [\"email: no recent session, skipped\"]\n\ndef test_enabled_origin_is_passed_through():\n    targets, warnings = resolve_cron_delivery(channel=\"slack\", chat_id=\"origin\", forward_channels=[], enabled_channels={\"slack\"})\n    assert [(item.channel, item.chat_id) for item in targets] == [(\"slack\", \"origin\")]\n    assert warnings == []\n""",
        ),
    )
