"""Project-local change journal. Only the small inbox index is mutable.

One SQLite transaction appends a transition and updates its projection. An OS file
lock protects a *long-running operation*, never the whole project or a DB transaction.
A chain of checksums detects corruption. It is not a signature against a local admin.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator

import portalocker

from rincode.maintenance.review_inputs import ReviewError, canonical, digest, project_root
from rincode.product import get_project_state_dir

_TRANSITIONS = {
    "": {"generating"},
    "generating": {"pending", "failed", "interrupted"},
    "pending": {"verifying", "rejected"},
    "verifying": {"verified", "failed", "interrupted", "inconclusive"},
    "inconclusive": set(),
    "verified": {"approved", "rejected"},
    "approved": {"approved"},  # A single patch_exported receipt, no change of review decision.
    "rejected": set(),
    "failed": set(),
    "interrupted": set(),
}
STATES = frozenset(_TRANSITIONS) - {""}
_SUMMARY = ("id", "source", "state", "created_at", "updated_at", "changed_paths")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    fingerprint TEXT NOT NULL,
    state TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    revision INTEGER NOT NULL,
    head TEXT NOT NULL,
    summary TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS inbox_state_time ON inbox(state,updated_at DESC,id);
CREATE INDEX IF NOT EXISTS inbox_time ON inbox(updated_at DESC,id);
CREATE TABLE IF NOT EXISTS transitions (
    id TEXT NOT NULL REFERENCES inbox(id),
    revision INTEGER NOT NULL,
    entry TEXT NOT NULL,
    PRIMARY KEY(id,revision)
);
CREATE TRIGGER IF NOT EXISTS transitions_no_update BEFORE UPDATE ON transitions
BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS transitions_no_delete BEFORE DELETE ON transitions
BEGIN SELECT RAISE(ABORT, 'append only'); END;
"""


def _summary(record: dict[str, Any]) -> dict[str, Any]:
    return {**{k: record[k] for k in _SUMMARY}, "instruction": record["instruction"][:200]}


def _checked_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ReviewError("变更编号无效")
    return value


class BusyReviewError(ReviewError):
    """An operation still owns its project-local process lock."""


def _is_initialized(db: sqlite3.Connection) -> bool:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, 1):
        raise ReviewError("当前版本暂不支持该变更数据库")
    return version == 1


def _fold(previous: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """One projection rule for both committing and reconstructing the journal."""
    event = entry["event"]
    state, reason = event["state"], event["reason"]
    if entry["previous"] != previous.get("head", "") or state not in _TRANSITIONS[previous.get("state", "")]:
        raise ReviewError("当前状态不允许此操作")
    if previous.get("state") == "approved" and (reason != "patch_exported" or previous["reason"] == "patch_exported"):
        raise ReviewError("已通过的决定不能修改")
    record = {
        **previous,
        **entry["fields"],
        "created_at": previous.get("created_at", event["at"]),
        "updated_at": event["at"],
        "state": state,
        "reason": reason,
        "events": [*previous.get("events", []), event],
        "head": digest(entry),
    }
    if reason == "review_approved":
        record["approval_sha256"] = record["head"]
    return record


class Journal:
    def __init__(self, project: Path):
        self.project = project_root(project)
        self.directory = get_project_state_dir(self.project) / "maintenance"
        if self.directory.resolve().is_relative_to(self.project) or self.directory.is_symlink():
            raise ReviewError("请将 RinCode 状态目录放在项目之外")
        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.database = self.directory / "reviews.sqlite3"
        if self.database.is_symlink():
            raise ReviewError("变更数据库不能是链接")
        self._initialize()
        self.reconcile()

    def _initialize(self) -> None:
        # Two concurrent upgrades from rollback journaling to WAL can both hold
        # shared locks. A busy timeout cannot resolve that lock upgrade conflict.
        # Drop the read connection first, then serialize only the cold path.
        if self.database.is_file():
            with closing(sqlite3.connect(self.database, timeout=10)) as db:
                if _is_initialized(db):
                    return
        guard = self.directory / "schema.guard"
        if guard.is_symlink():
            raise ReviewError("变更存储初始化锁不能是链接")
        try:
            with (
                portalocker.Lock(guard, mode="a", timeout=10, check_interval=0.025),
                closing(sqlite3.connect(self.database, timeout=10)) as db,
            ):
                if _is_initialized(db):
                    return
                if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                    raise ReviewError("当前文件系统不支持变更记录所需的 WAL 模式")
                db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "\nPRAGMA user_version=1;\nCOMMIT;")
        except portalocker.exceptions.LockException:
            raise BusyReviewError("其他进程正在初始化变更存储，请稍后重试") from None

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.database, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    @contextmanager
    def owner(self, change_id: str, *, creating: bool = False) -> Iterator[None]:
        path = self.directory / f"{_checked_id(change_id)}.lock"
        if not creating:
            with self._transaction() as db:
                if not db.execute("SELECT 1 FROM inbox WHERE id=?", (change_id,)).fetchone():
                    raise ReviewError("当前项目没有这条变更")
        if path.is_symlink():
            raise ReviewError("变更操作锁不能是链接")
        lock = portalocker.Lock(path, mode="a", timeout=0)
        try:
            lock.acquire()
        except portalocker.exceptions.AlreadyLocked:
            raise BusyReviewError("变更正在处理中，请刷新查看") from None
        try:
            yield
        finally:
            lock.release()

    def reconcile(self) -> None:
        """Fence a crashed worker without relying on a reusable PID or replaying its side effects."""
        with self._transaction() as db:
            live = db.execute("SELECT id FROM inbox WHERE state IN ('generating','verifying')").fetchall()
        for (change_id,) in live:
            try:
                with self.owner(change_id):
                    current = self.get(change_id)
                    if current["state"] in {"generating", "verifying"}:
                        self.advance(current, "interrupted", "worker_lost")
            except BusyReviewError:
                continue

    @contextmanager
    def reserve(self, initial: dict[str, Any]) -> Iterator[tuple[dict[str, Any], bool]]:
        """Reserve before touching the provider. Same key + other content is a conflict."""
        with ExitStack() as owner:
            with self._transaction(write=True) as db:
                old = db.execute("SELECT id FROM inbox WHERE request_id=?", (initial["request_id"],)).fetchone()
                if old:
                    record = self._read(db, old["id"])
                    if record["fingerprint"] != initial["fingerprint"]:
                        raise ReviewError("该请求编号已绑定不同的任务、输入或策略，请使用新的请求编号")
                else:
                    # Commit and expose a running job only after obtaining its lock.
                    # Duplicate submissions create neither another job nor another lock file.
                    owner.enter_context(self.owner(initial["id"], creating=True))
                    db.execute(
                        "INSERT INTO inbox VALUES (?,?,?,'','',0,'','')",
                        (initial["id"], initial["request_id"], initial["fingerprint"]),
                    )
                    record = self._append(db, initial, "generating", "requested", "", initial)
            yield record, old is None

    def advance(
        self, previous: dict[str, Any], state: str, reason: str, *, note: str = "", fields: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        with self._transaction(write=True) as db:
            current = self._read(db, previous["id"])
            if current["head"] != previous["head"]:
                raise ReviewError("变更已由其他操作更新，请重新审阅")
            return self._append(db, current, state, reason, note, fields or {})

    def _append(self, db, current, state, reason, note, fields) -> dict[str, Any]:
        at = datetime.now(UTC).isoformat(timespec="microseconds")
        revision = len(current.get("events", [])) + 1
        change_id = current["id"]
        event = {"at": at, "state": state, "reason": reason, "note": note}
        entry = {"previous": current.get("head", ""), "event": event, "fields": fields}
        record = _fold(current, entry)
        db.execute("INSERT INTO transitions VALUES (?,?,?)", (change_id, revision, canonical(entry)))
        db.execute(
            "UPDATE inbox SET state=?,updated_at=?,revision=?,head=?,summary=? WHERE id=?",
            (state, at, revision, record["head"], canonical(_summary(record)), change_id),
        )
        return record

    def _read(self, db: sqlite3.Connection, change_id: str) -> dict[str, Any]:
        row = db.execute("SELECT * FROM inbox WHERE id=?", (_checked_id(change_id),)).fetchone()
        if not row:
            raise ReviewError("当前项目没有这条变更")
        record: dict[str, Any] = {"state": "", "head": "", "events": []}
        try:
            for revision, content in db.execute(
                "SELECT revision,entry FROM transitions WHERE id=? ORDER BY revision", (change_id,)
            ):
                if revision != 1 + len(record["events"]):
                    raise ValueError
                record = _fold(record, json.loads(content))
            if (
                any(
                    row[key] != record[key]
                    for key in ("id", "state", "request_id", "fingerprint", "updated_at", "head")
                )
                or row["revision"] != len(record["events"])
                or row["summary"] != canonical(_summary(record))
                or record["project"] != str(self.project)
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise ReviewError("变更记录完整性校验失败，已停止操作") from None
        return record

    def get(self, change_id: str) -> dict[str, Any]:
        with self._transaction() as db:
            return self._read(db, change_id)

    def recent(self, limit: int) -> Iterator[dict[str, Any]]:
        """Admission order, independent of later decisions. One consistent read snapshot."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ReviewError("统计窗口需为 1 到 1000 条记录")
        with self._transaction() as db:
            for (change_id,) in db.execute("SELECT id FROM inbox ORDER BY rowid DESC LIMIT ?", (limit,)):
                yield self._read(db, change_id)

    def page(self, limit: int = 25, offset: int = 0, state: str | None = None) -> dict[str, Any]:
        if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 100 or not 0 <= offset <= 2**31:
            raise ReviewError("分页参数无效")
        if state is not None and state not in STATES:
            raise ReviewError("变更筛选状态无效")
        where, values = (" WHERE state=?", (state,)) if state else ("", ())
        with self._transaction() as db:
            total = db.execute("SELECT count(*) FROM inbox" + where, values).fetchone()[0]
            rows = db.execute(
                "SELECT summary FROM inbox" + where + " ORDER BY updated_at DESC,id LIMIT ? OFFSET ?",
                (*values, limit, offset),
            )
            return {"items": [json.loads(row[0]) for row in rows], "total": total}
