"""Bounded, read-only, in-memory index for one workspace. No model or network."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from rincode.locator.ranking import MAX_BYTES, MAX_QUERY, Hit, Source, included, index_source, rank

_MAX_FILES = 20_000
_MAX_TOTAL = 96 * 1024 * 1024
_DEADLINE = 25.0
Fingerprint = tuple[int, int, int, int, int]


@dataclass(frozen=True, slots=True)
class Search:
    matches: list[Hit]
    indexed: int
    reused: int
    skipped: int


def _git_paths(root: Path) -> set[str] | None:
    if not (root / ".git").exists():
        return None
    git = shutil.which("git")
    if not git:
        raise ValueError("Git is required to honor ignore rules in this workspace.")
    command = [
        git,
        "-c",
        "core.fsmonitor=false",
        "ls-files",
        "-z",
        "--cached",
        "--others",
        "--exclude-standard",
        "--",
        "*.py",
    ]
    env = {
        "PATH": os.environ["PATH"],
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
    }
    proc = subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=5, check=False)
    if proc.returncode:
        raise ValueError("Cannot list files via Git. Check the workspace root.")
    return {name for name in os.fsdecode(proc.stdout).split("\0") if included(name)}


def _paths(root: Path, deadline: float, cancel: threading.Event | None) -> Iterator[tuple[str, str, int | None]]:
    """Yield relative display name, open target and its short-lived parent descriptor."""
    allowed = _git_paths(root)
    parents = set()
    if allowed is not None:
        for path in allowed:
            parent = path.rpartition("/")[0]
            while parent and parent not in parents:
                parents.add(parent)
                parent = parent.rpartition("/")[0]

    # Descriptor-relative reads avoid resolving every ancestor once per file.
    # fwalk does not follow directory symlinks. Its descriptor is only valid
    # until the next directory, so read each file before advancing.
    if hasattr(os, "fwalk"):
        directories = os.fwalk(root, follow_symlinks=False)
    else:
        directories = ((d, dirs, files, None) for d, dirs, files in os.walk(root, followlinks=False))
    for directory, dirs, files, fd in directories:
        if cancel is not None and cancel.is_set():
            raise InterruptedError("Search cancelled.")
        if time.monotonic() > deadline:
            raise TimeoutError("Search timed out. Use a smaller project root.")
        relative = os.path.relpath(directory, root).replace(os.sep, "/")
        prefix = "" if relative == "." else relative + "/"
        if allowed is not None:
            dirs[:] = [d for d in dirs if prefix + d in parents]
        else:
            dirs[:] = [
                d for d in dirs if included(d + "/x.py") and not os.path.lexists(os.path.join(directory, d, ".git"))
            ]
        for name in files:
            path = prefix + name
            if not (path in allowed if allowed is not None else included(name)):
                continue
            if fd is not None:
                yield path, name, fd
            else:
                absolute = root / path
                if absolute.resolve() == absolute and absolute.is_relative_to(root):
                    yield path, str(absolute), None


def _fingerprint(info: os.stat_result) -> Fingerprint:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read(path: str, key: Fingerprint, name: str, fd: int | None) -> Source | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags, dir_fd=fd), "rb") as stream:
        if _fingerprint(os.fstat(stream.fileno())) != key:
            return None
        raw = stream.read(MAX_BYTES + 1)
        if _fingerprint(os.fstat(stream.fileno())) != key:
            return None
    return index_source(name, raw)


class WorkspaceIndex:
    """Refresh at query time. Publish a new snapshot only after a full scan."""

    def __init__(self, workspace: Path):
        self.root = workspace.resolve()
        self._cache: dict[str, tuple[Fingerprint, Source]] = {}
        self._lock = threading.Lock()

    def search(self, query: str, limit: int = 5, *, cancel: threading.Event | None = None) -> Search:
        if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY:
            raise ValueError(f"query must contain 1–{MAX_QUERY} characters")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 20:
            raise ValueError("limit must be 1–20")
        if self.root.parent == self.root or self.root in {
            Path.home().resolve(),
            Path("/proc"),
            Path("/sys"),
            Path("/dev"),
        }:
            raise ValueError("Select a project directory rather than a home or system root.")
        if not self.root.is_dir():
            raise ValueError("Project directory does not exist.")
        deadline = time.monotonic() + _DEADLINE
        if not self._lock.acquire(timeout=_DEADLINE):
            raise TimeoutError("A repository scan is already running.")
        try:
            fresh: dict[str, tuple[Fingerprint, Source]] = {}
            reused = skipped = total = 0
            for index, (name, path, fd) in enumerate(_paths(self.root, deadline, cancel), start=1):
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("Search cancelled.")
                if time.monotonic() >= deadline:
                    raise TimeoutError("Search timed out. Use a smaller project root.")
                if index > _MAX_FILES:
                    raise ValueError("Too many Python files. Use a smaller project root.")
                try:
                    info = os.stat(path, dir_fd=fd, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
                        skipped += 1
                        continue
                    total += info.st_size
                    if total > _MAX_TOTAL:
                        raise ValueError("Python sources exceed 96 MiB. Use a smaller project root.")
                    key = _fingerprint(info)
                    previous = self._cache.get(name)
                    if previous is not None and previous[0] == key:
                        fresh[name] = previous
                        reused += 1
                        continue
                    doc = _read(path, key, name, fd)
                except (OSError, RuntimeError):
                    skipped += 1
                    continue
                if doc is None:
                    skipped += 1
                    continue
                fresh[name] = (key, doc)
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Search cancelled.")
            self._cache = fresh
        finally:
            self._lock.release()
        hits = rank([doc for _, doc in fresh.values()], query, limit).best
        return Search(hits, len(fresh), reused, skipped)
