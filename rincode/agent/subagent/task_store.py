"""Durable, owner-scoped records for background subagents.

The store is an audit/recovery aid, not a work queue: interrupted work is never
replayed automatically, so tool side effects are not claimed to be exactly-once.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

_LIVE_STATUSES = ("queued", "running")
_CREDENTIAL_FIELD = r"(?:api[_-]?key|(?:access|refresh)[_-]?token|token|password|client[_-]?secret|secret|authorization)"
_DOUBLE_QUOTED_SECRET_FIELD = re.compile(
    rf'(?i)(?P<prefix>"{_CREDENTIAL_FIELD}"\s*:\s*)"(?:\\.|[^"\\\r\n])*"'
)
_SINGLE_QUOTED_SECRET_FIELD = re.compile(
    rf"(?i)(?P<prefix>'{_CREDENTIAL_FIELD}'\s*:\s*)'(?:\\.|[^'\\\r\n])*'"
)
_AUTHORIZATION_HEADER = re.compile(r"(?im)(?P<prefix>\b(?:proxy-)?authorization\s*[:=]\s*)[^\r\n]*")
_URL_QUERY_SECRET = re.compile(rf"(?i)(?P<prefix>[?&]{_CREDENTIAL_FIELD}=)[^&#\s\"']*")
_SECRET_VALUE = re.compile(rf"(?i)\b(?P<field>{_CREDENTIAL_FIELD})\b(?P<separator>\s*[:=]\s*)[^\s,;&]+")


def _redact(value: str) -> str:
    """Redact common explicit credential fields before persistence.

    This deliberately targets quoted JSON/Python fields, Authorization headers,
    URL query fields, and plain assignments. It is not a general secret scanner.
    """
    value = _DOUBLE_QUOTED_SECRET_FIELD.sub(lambda match: f'{match.group("prefix")}"[REDACTED]"', value)
    value = _SINGLE_QUOTED_SECRET_FIELD.sub(lambda match: f"{match.group('prefix')}'[REDACTED]'", value)
    value = _AUTHORIZATION_HEADER.sub(lambda match: f'{match.group("prefix")}[REDACTED]', value)
    value = _URL_QUERY_SECRET.sub(lambda match: f'{match.group("prefix")}[REDACTED]', value)
    return _SECRET_VALUE.sub(
        lambda match: f'{match.group("field")}{match.group("separator")}[REDACTED]', value
    )


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class SubagentTaskStore:
    """A small SQLite journal whose rows can only be updated by their owner."""

    def __init__(self, state: Path, owner_id: str):
        state.mkdir(parents=True, exist_ok=True)
        self._owner_id = owner_id
        self._owner_pid = os.getpid()
        self._path = state / "subagent_tasks.sqlite3"
        self._conn = sqlite3.connect(self._path)
        self._closed = False
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS subagent_tasks (
                task_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                owner_pid INTEGER NOT NULL,
                session_key TEXT NOT NULL,
                label TEXT NOT NULL,
                status TEXT NOT NULL,
                result TEXT,
                delivery_status TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS subagent_tasks_session_updated ON subagent_tasks(session_key, updated_at DESC)"
        )
        self._conn.commit()
        self.reconcile_dead_owners()

    def reconcile_dead_owners(self) -> int:
        """Mark records abandoned by a dead process; never touch a live owner."""
        rows = self._conn.execute(
            "SELECT task_id, owner_pid FROM subagent_tasks WHERE status IN (?, ?)", _LIVE_STATUSES
        ).fetchall()
        stale = [
            task_id for task_id, owner_pid in rows if owner_pid != self._owner_pid and not _pid_is_alive(owner_pid)
        ]
        if stale:
            now = time.time()
            self._conn.executemany(
                "UPDATE subagent_tasks SET status='interrupted', delivery_status='reconciliation_required', "
                "updated_at=? WHERE task_id=?",
                [(now, task_id) for task_id in stale],
            )
            self._conn.commit()
        pending_delivery = self._conn.execute(
            "SELECT task_id, owner_pid FROM subagent_tasks "
            "WHERE status NOT IN (?, ?) AND delivery_status IN ('pending', 'submitted')",
            _LIVE_STATUSES,
        ).fetchall()
        unconfirmed = [
            task_id
            for task_id, owner_pid in pending_delivery
            if owner_pid != self._owner_pid and not _pid_is_alive(owner_pid)
        ]
        if unconfirmed:
            now = time.time()
            self._conn.executemany(
                "UPDATE subagent_tasks SET delivery_status='reconciliation_required', updated_at=? WHERE task_id=?",
                [(now, task_id) for task_id in unconfirmed],
            )
            self._conn.commit()
        return len(stale) + len(unconfirmed)

    def create(self, *, task_id: str, session_key: str, label: str) -> None:
        now = time.time()
        self._conn.execute(
            "INSERT INTO subagent_tasks(task_id, owner_id, owner_pid, session_key, label, status, result, "
            "delivery_status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'queued', NULL, 'pending', ?, ?)",
            (task_id, self._owner_id, self._owner_pid, session_key, _redact(label), now, now),
        )
        self._conn.commit()

    def update(
        self, task_id: str, *, status: str | None = None, result: str | None = None, delivery_status: str | None = None
    ) -> None:
        values: list[Any] = []
        fields: list[str] = []
        if status is not None:
            fields.append("status=?")
            values.append(status)
        if result is not None:
            fields.append("result=?")
            values.append(_redact(result))
        if delivery_status is not None:
            fields.append("delivery_status=?")
            values.append(delivery_status)
        if not fields:
            return
        fields.append("updated_at=?")
        values.extend([time.time(), task_id, self._owner_id])
        self._conn.execute(f"UPDATE subagent_tasks SET {', '.join(fields)} WHERE task_id=? AND owner_id=?", values)
        self._conn.commit()

    def get(self, task_id: str, *, session_key: str) -> dict[str, Any] | None:
        conn, transient = self._read_connection()
        try:
            row = conn.execute(
                "SELECT task_id, session_key, label, status, result, delivery_status, created_at, updated_at "
                "FROM subagent_tasks WHERE task_id=? AND session_key=?",
                (task_id, session_key),
            ).fetchone()
        finally:
            if transient:
                conn.close()
        return self._record(row)

    def list(self, *, session_key: str, limit: int) -> list[dict[str, Any]]:
        conn, transient = self._read_connection()
        try:
            rows = conn.execute(
                "SELECT task_id, session_key, label, status, result, delivery_status, created_at, updated_at "
                "FROM subagent_tasks WHERE session_key=? ORDER BY updated_at DESC LIMIT ?",
                (session_key, limit),
            ).fetchall()
        finally:
            if transient:
                conn.close()
        return [record for row in rows if (record := self._record(row)) is not None]

    def close(self) -> None:
        if not self._closed:
            self._conn.close()
            self._closed = True

    def _read_connection(self) -> tuple[sqlite3.Connection, bool]:
        if not self._closed:
            return self._conn, False
        return sqlite3.connect(f"file:{self._path}?mode=ro", uri=True), True

    @staticmethod
    def _record(row: tuple[Any, ...] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        keys = ("task_id", "session_key", "label", "status", "result", "delivery_status", "created_at", "updated_at")
        return dict(zip(keys, row, strict=True))
