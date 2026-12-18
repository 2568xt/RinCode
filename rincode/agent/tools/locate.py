"""Expose Python issue localization as a bounded read-only Agent tool."""

import asyncio
import json
import subprocess
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any

from rincode.agent.tools.base import Tool
from rincode.agent.tools.execution import ToolCapability, ToolEffect
from rincode.locator.ranking import MAX_QUERY
from rincode.locator.workspace import WorkspaceIndex


class LocateCodeTool(Tool):
    name = "locate_code"
    description = (
        "Rank Python files in this workspace for a bug report, symptom, identifier or traceback. "
        "Returns candidate paths and matched symbol definitions with line numbers. "
        "Use read_file to verify the cause before editing. No model call."
    )
    capability = ToolCapability(effect=ToolEffect.READ, concurrency_safe=True)
    timeout_seconds = 32.0

    def __init__(self, workspace: Path):
        self.index = WorkspaceIndex(workspace)

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": MAX_QUERY},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            },
            "required": ["query"],
            "additionalProperties": False,
        }

    async def execute(self, query: str, limit: int = 5, **kwargs: Any) -> str:
        if kwargs:
            return "Error: only query and limit are supported."
        stop = threading.Event()
        try:
            result = await asyncio.to_thread(self.index.search, query, limit, cancel=stop)
        except asyncio.CancelledError:
            stop.set()
            raise
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            return f"Error: unable to locate code ({exc})."
        return json.dumps(asdict(result), ensure_ascii=False)
