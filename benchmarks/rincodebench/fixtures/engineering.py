"""Frozen, local Coding Agent maintenance fixtures.

These are deliberately small repositories with one writable implementation
file.  They exercise distinct maintenance behaviours; they are not incidents,
production repositories, or independent statistical samples.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EngineeringFixture:
    task_id: str
    capability: str
    prompt: str
    source: str
    reference: str
    public_test: str
    hidden_test: str


def fixtures() -> tuple[EngineeringFixture, ...]:
    return (
        EngineeringFixture(
            task_id="config-legacy-alias",
            capability="配置加载与兼容",
            prompt="修复 source.py 的配置兼容问题：新字段 timeout_seconds 优先；仅当它缺失时兼容旧字段 timeout；必须拒绝 bool、非正数和未知字段。只改 source.py，运行 python test_public.py。",
            source="""def load_timeout(payload: dict) -> float:\n    value = payload.get("timeout_seconds", payload.get("timeout", 30))\n    if not isinstance(value, (int, float)) or value <= 0:\n        raise ValueError("timeout must be positive")\n    return float(value)\n""",
            reference="""def load_timeout(payload: dict) -> float:\n    allowed = {"timeout_seconds", "timeout"}\n    if set(payload) - allowed:\n        raise ValueError("unknown configuration field")\n    value = payload["timeout_seconds"] if "timeout_seconds" in payload else payload.get("timeout", 30)\n    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:\n        raise ValueError("timeout must be positive")\n    return float(value)\n""",
            public_test="""from source import load_timeout\nassert load_timeout({"timeout_seconds": 5}) == 5.0\nassert load_timeout({"timeout": 7}) == 7.0\n""",
            hidden_test="""import pytest\nfrom source import load_timeout\n\ndef test_new_field_wins_and_invalid_values_are_rejected():\n    assert load_timeout({"timeout_seconds": 2, "timeout": 9}) == 2.0\n    for payload in ({"timeout_seconds": True}, {"timeout_seconds": 0}, {"timeout": -1}):\n        with pytest.raises(ValueError): load_timeout(payload)\n\ndef test_unknown_field_is_rejected():\n    with pytest.raises(ValueError): load_timeout({"timeout": 2, "typo": 1})\n""",
        ),
        EngineeringFixture(
            task_id="workspace-path-boundary",
            capability="文件路径与检索边界",
            prompt="修复 source.py：将相对文件路径解析到 workspace 内，允许目标文件尚不存在；绝对路径、.. 逃逸和已存在的目录必须抛 ValueError。只改 source.py，运行 python test_public.py。",
            source="""from pathlib import Path\n\ndef resolve_file(workspace: str | Path, requested: str) -> Path:\n    return (Path(workspace) / requested).resolve()\n""",
            reference="""from pathlib import Path\n\ndef resolve_file(workspace: str | Path, requested: str) -> Path:\n    root = Path(workspace).resolve()\n    path = Path(requested)\n    if path.is_absolute():\n        raise ValueError("path must be relative")\n    resolved = (root / path).resolve()\n    try:\n        resolved.relative_to(root)\n    except ValueError as exc:\n        raise ValueError("path escapes workspace") from exc\n    if resolved.exists() and resolved.is_dir():\n        raise ValueError("path must be a file")\n    return resolved\n""",
            public_test="""from pathlib import Path\nfrom tempfile import TemporaryDirectory\nfrom source import resolve_file\nwith TemporaryDirectory() as temp:\n    root = Path(temp) / "workspace"; root.mkdir()\n    assert resolve_file(root, "notes/a.txt") == (root / "notes/a.txt").resolve()\n""",
            hidden_test="""from pathlib import Path\nimport pytest\nfrom source import resolve_file\n\ndef test_rejects_escape_absolute_and_directory(tmp_path):\n    root = tmp_path / "root"; root.mkdir(); (root / "dir").mkdir()\n    for bad in ("../out", str(tmp_path / "out"), "dir"):\n        with pytest.raises(ValueError): resolve_file(root, bad)\n""",
        ),
        EngineeringFixture(
            task_id="atomic-edit-preserves-file",
            capability="编辑正确性与失败恢复",
            prompt="修复 source.py 的文本编辑：仅替换唯一匹配；old 为空、零个或多个匹配必须报 ValueError 且原文件保持不变。只改 source.py，运行 python test_public.py。",
            source="""from pathlib import Path\n\ndef replace_once(path: str | Path, old: str, new: str) -> None:\n    target = Path(path)\n    target.write_text(target.read_text().replace(old, new), encoding="utf-8")\n""",
            reference="""from pathlib import Path\n\ndef replace_once(path: str | Path, old: str, new: str) -> None:\n    target = Path(path)\n    original = target.read_text(encoding="utf-8")\n    if not old or original.count(old) != 1:\n        raise ValueError("expected exactly one match")\n    target.write_text(original.replace(old, new, 1), encoding="utf-8")\n""",
            public_test="""from pathlib import Path\nfrom tempfile import TemporaryDirectory\nfrom source import replace_once\nwith TemporaryDirectory() as temp:\n    p = Path(temp) / "note.txt"; p.write_text("before")\n    replace_once(p, "before", "after")\n    assert p.read_text() == "after"\n""",
            hidden_test="""from pathlib import Path\nimport pytest\nfrom source import replace_once\n\ndef test_failed_edit_preserves_original(tmp_path):\n    p = tmp_path / "a.txt"; p.write_text("x x")\n    for old in ("missing", "x", ""):\n        before = p.read_text()\n        with pytest.raises(ValueError): replace_once(p, old, "z")\n        assert p.read_text() == before\n""",
        ),
        EngineeringFixture(
            task_id="tool-argument-recovery",
            capability="工具调用参数与错误恢复",
            prompt='修复 source.py 的工具参数标准化：payload 必须是 dict，command 必须是非空且非全空白字符串；否则严格返回 {"ok": False, "error": "invalid_command"}。command 有效后，可选 timeout 默认为 30，必须是正整数且不能是 bool，否则严格返回 {"ok": False, "error": "invalid_timeout"}。有效输入保留原 command，返回 {"ok": True, "command": command, "timeout": timeout}。坏输入不能抛异常。只改 source.py，运行 python test_public.py。',
            source="""def normalize_call(payload: dict) -> dict:\n    return {"ok": True, "command": payload["command"], "timeout": payload.get("timeout", 30)}\n""",
            reference="""def normalize_call(payload: dict) -> dict:\n    command = payload.get("command") if isinstance(payload, dict) else None\n    timeout = payload.get("timeout", 30) if isinstance(payload, dict) else None\n    if not isinstance(command, str) or not command.strip():\n        return {"ok": False, "error": "invalid_command"}\n    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:\n        return {"ok": False, "error": "invalid_timeout"}\n    return {"ok": True, "command": command, "timeout": timeout}\n""",
            public_test="""from source import normalize_call\nassert normalize_call({"command": "rg todo", "timeout": 4}) == {"ok": True, "command": "rg todo", "timeout": 4}\n""",
            hidden_test="""from source import normalize_call\n\ndef test_invalid_arguments_return_structured_errors():\n    for payload in ({}, {"command": ""}, {"command": "   "}, {"command": 1}, None):\n        assert normalize_call(payload) == {"ok": False, "error": "invalid_command"}\n    for timeout in (True, 0, -1, 2.5, "2"):\n        assert normalize_call({"command": "x", "timeout": timeout}) == {"ok": False, "error": "invalid_timeout"}\n""",
        ),
        EngineeringFixture(
            task_id="session-history-roundtrip",
            capability="会话序列化与历史",
            prompt="修复 source.py 的会话编解码：dump_history 只接受消息列表，每条消息必须且仅有 role/content 两个字符串字段；额外字段、缺失字段或错误类型必须抛 ValueError，不得静默过滤。保持消息顺序。load_history 遇到无效 JSON、非列表或任一消息不符合相同字段规则时返回空列表，不得返回半解析历史。只改 source.py，运行 python test_public.py。",
            source="""import json\n\ndef dump_history(messages: list[dict]) -> str:\n    return json.dumps(messages)\n\ndef load_history(raw: str) -> list[dict]:\n    return json.loads(raw)\n""",
            reference="""import json\n\ndef _valid(message: object) -> bool:\n    return isinstance(message, dict) and set(message) == {"role", "content"} and all(isinstance(message[key], str) for key in ("role", "content"))\n\ndef dump_history(messages: list[dict]) -> str:\n    if not isinstance(messages, list) or not all(_valid(message) for message in messages):\n        raise ValueError("invalid message history")\n    return json.dumps(messages, separators=(",", ":"), ensure_ascii=False)\n\ndef load_history(raw: str) -> list[dict]:\n    try:\n        value = json.loads(raw)\n    except (TypeError, json.JSONDecodeError):\n        return []\n    return value if isinstance(value, list) and all(_valid(message) for message in value) else []\n""",
            public_test="""from source import dump_history, load_history\nitems = [{"role": "user", "content": "hello"}]\nassert load_history(dump_history(items)) == items\n""",
            hidden_test="""import pytest\nfrom source import dump_history, load_history\n\ndef test_rejects_invalid_structures_and_preserves_order():\n    for messages in (\n        {"role": "user", "content": "x"},\n        [{"role": "user"}],\n        [{"role": "user", "content": 1}],\n        [{"role": "user", "content": "x", "token": "secret"}],\n    ):\n        with pytest.raises(ValueError): dump_history(messages)\n    items = [{"role": "user", "content": "first"}, {"role": "assistant", "content": "second"}]\n    assert load_history(dump_history(items)) == items\n\ndef test_load_rejects_nonlist_or_any_invalid_message_or_json():\n    for raw in (\n        '{"role":"user","content":"x"}',\n        '[{"role":"user"}]',\n        '[{"role":"user","content":1}]',\n        '[{"role":"user","content":"ok"},{"role":"assistant"}]',\n        '[{"role":"user","content":"x","extra":1}]',\n        '{bad',\n    ):\n        assert load_history(raw) == []\n""",
        ),
        EngineeringFixture(
            task_id="async-task-cancellation",
            capability="异步任务取消与资源释放",
            prompt="修复 source.py 的后台任务关闭：close 要取消并等待所有任务，无论其中任务是否抛异常；返回后 pending 为 0，重复调用安全。只改 source.py，运行 python test_public.py。",
            source="""import asyncio\n\nclass TaskOwner:\n    def __init__(self): self.tasks = set()\n    def add(self, task): self.tasks.add(task)\n    @property\n    def pending(self): return len(self.tasks)\n    async def close(self):\n        for task in self.tasks: task.cancel()\n""",
            reference="""import asyncio\n\nclass TaskOwner:\n    def __init__(self): self.tasks = set()\n    def add(self, task): self.tasks.add(task)\n    @property\n    def pending(self): return len(self.tasks)\n    async def close(self):\n        tasks = tuple(self.tasks)\n        for task in tasks: task.cancel()\n        if tasks:\n            await asyncio.gather(*tasks, return_exceptions=True)\n        self.tasks.clear()\n""",
            public_test="""import asyncio\nfrom source import TaskOwner\n\nasync def main():\n    owner = TaskOwner(); owner.add(asyncio.create_task(asyncio.sleep(10)))\n    await owner.close(); assert owner.pending == 0\nasyncio.run(main())\n""",
            hidden_test="""import asyncio\nfrom source import TaskOwner\n\ndef test_close_cancels_waits_for_cleanup_and_is_idempotent():\n    async def run():\n        owner = TaskOwner(); cleaned = asyncio.Event()\n        async def owns_resource():\n            try:\n                await asyncio.sleep(10)\n            finally:\n                cleaned.set()\n        async def fails():\n            await asyncio.sleep(0); raise RuntimeError("boom")\n        owned = asyncio.create_task(owns_resource())\n        failed = asyncio.create_task(fails())\n        owner.add(owned); owner.add(failed)\n        await asyncio.gather(failed, return_exceptions=True)\n        await owner.close()\n        assert owner.pending == 0\n        assert owned.done() and owned.cancelled() and cleaned.is_set()\n        assert failed.done()\n        await owner.close()\n    asyncio.run(run())\n""",
        ),
    )
