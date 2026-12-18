#!/usr/bin/env python3
"""Fail closed when the tracked release tree crosses the publication boundary."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path
from typing import Iterable

ALLOWED_ROOT_DIRECTORIES = {
    "LICENSES",
    "benchmarks",
    "docs",
    "rincode",
    "scripts",
    "tests",
    "ui-desktop",
    "ui-tui",
}
ALLOWED_ROOT_FILES = {
    ".gitignore",
    ".pre-commit-config.yaml",
    "LICENSE",
    "CONTRIBUTING.md",
    "Makefile",
    "NOTICES.md",
    "README.md",
    "README.zh-CN.md",
    "SECURITY.md",
    "commitlint.config.cjs",
    "eslint.base.mjs",
    "hatch_build.py",
    "install.ps1",
    "install.sh",
    "package-lock.json",
    "package.json",
    "prettier.config.mjs",
    "pyproject.toml",
    "uv.lock",
}
ALLOWED_GITEE_FILES = {
    ".gitee/ISSUE_TEMPLATE.zh-CN.md",
    ".gitee/PULL_REQUEST_TEMPLATE.zh-CN.md",
}
FORBIDDEN_PATHS = {
    "AGENTS.md",
    "CHANGELOG.md",
    "CLAUDE.md",
    "CODE_OF_CONDUCT.md",
    "CONTEXT-MAP.md",
    "CONTEXT.md",
    "RELEASING.md",
    "ui-tui/CONTEXT.md",
}
ALLOWED_EVALUATION_DOCS = {
    "docs/evaluation/README.md",
    "docs/evaluation/runtime-scheduler-experiments.md",
    "docs/evaluation/tokenwise-cost.md",
    "docs/evaluation/tracing-overhead.md",
}
ALLOWED_DESKTOP_DOCS = {
    "docs/brand/README.md",
    "docs/desktop/implementation-contract.md",
    "docs/desktop/verification.md",
}
DESKTOP_ENTRY = "ui-desktop/index.html"
DESKTOP_FILES = {
    DESKTOP_ENTRY,
    "ui-desktop/README.md",
    "ui-desktop/package.json",
    "ui-desktop/package-lock.json",
    "ui-desktop/tsconfig.json",
}
# Match the immediate parent, not arbitrary subtrees such as dist/ or out/.
DESKTOP_SOURCE_SUFFIXES = {
    "ui-desktop/electron": {".cjs"},
    "ui-desktop/electron/tests": {".mjs"},
    "ui-desktop/scripts": {".cjs", ".mjs"},
    "ui-desktop/src": {".ts", ".tsx"},
    "ui-desktop/src/components": {".tsx", ".css"},
    "ui-desktop/src/hooks": {".ts"},
    "ui-desktop/src/styles": {".css"},
    "ui-desktop/src/utils": {".ts"},
}
# Only reviewed product artwork and screenshots of isolated demo projects.
# New images, even replacements at the same path, require a fresh review.
REVIEWED_ASSETS = {
    "docs/brand/banner.svg": "3f0d11fc9daca8ebdaa378812b27f713c10a3b2b663587499eb3e877bbb3f9bc",
    "docs/brand/mark.svg": "8a0bdeca837a5c6dfac1f417afdb353df17249fc362e023220dc882bd6c02545",
    "docs/desktop/conversation-archive.png": "860154cf576b7e4226a96fc06ffeabec4c4593cb8c3d88ee77e2b6ed6e980226",
    "docs/desktop/conversation-search.png": "e7a717b0969937d55971409275e396b677d6647725711fa3cc53b388f3564753",
    "docs/desktop/model-picker.png": "15771440463504dadd973dd379be6a16626af84410f5191012ce2344c8ee113f",
    "docs/desktop/project-history.png": "2a001bad00f4d863cc3d2b8d7d56ba4dc4e3a79451125d5894f0f9e7f3592ea0",
    "docs/desktop/screenshot.png": "0346acedff5958087d4a16194e85c35469592c8370ae0c7098694e2036a96ff4",
    "docs/desktop/table-and-sessions.png": "25637950b26c7a001e2f3a15003b9050171185963f55c9e66af39c01b447c7cb",
    "docs/desktop/welcome.png": "e757e1edd7bd8a90afb9eb1f15ba3a5bf88c99114e96f00329a2c3dd49fc1e02",
    "ui-desktop/assets/icon.icns": "e793dcc115062ac713d4f29723b16335297fa924bf2c3f1ca40ac06cbb336aff",
    "ui-desktop/assets/icon.png": "135a213ca6bdc7355aa9dcb1950203717cd4f06d10bad34b296a2c0ae92ac62f",
    "ui-desktop/assets/icon.svg": "ea7285653fbe014e08483118f831782e7fa5cc9a538364e28c2e482ba4e514f6",
}
MAX_FILE_BYTES = 1024 * 1024
FORBIDDEN_ASSET_SUFFIXES = {
    ".gif",
    ".html",
    ".icns",
    ".jpeg",
    ".jpg",
    ".mov",
    ".mp4",
    ".pdf",
    ".png",
    ".svg",
    ".wasm",
    ".webp",
}
FORBIDDEN_SECRET_SUFFIXES = {".key", ".p12", ".pem", ".pfx"}
FORBIDDEN_BENCHMARK_DIRECTORIES = {"evidence", "logs", "output", "outputs", "private", "raw", "results"}
FORBIDDEN_TEST_MARKERS = {
    "live_feishu",
    "openrouter",
    "private_real",
    "real_channel",
    "real_llm",
    "real_vm",
}
FORBIDDEN_TEXT = {
    "github.com/" + "Hackerismydream/" + "myna": "private repository reference",
    "github.com/" + "Hackerismydream/" + "rincode": "development repository reference",
    "raw.githubusercontent.com/" + "Hackerismydream": "development installer reference",
    "MYNA_" + "WHEEL_URL": "unpublished Memory wheel reference",
}
TEXT_SUFFIXES = {
    "",
    ".cjs",
    ".css",
    ".html",
    ".js",
    ".json",
    ".jsonl",
    ".md",
    ".mjs",
    ".ps1",
    ".py",
    ".sh",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".yaml",
    ".yml",
}


def _tracked_paths(root: Path) -> list[str]:
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git is required to inspect the release tree")
    output = subprocess.run(
        [git, "ls-files", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout
    return [item.decode("utf-8") for item in output.split(b"\0") if item]


def _documentation_allowed(path: str) -> bool:
    return (
        path.startswith("docs/onboarding/")
        or path.startswith("docs/examples/")
        or path in ALLOWED_EVALUATION_DOCS
        or path in ALLOWED_DESKTOP_DOCS
    )


def check_public_tree(root: Path, tracked_paths: Iterable[str] | None = None) -> list[str]:
    paths = list(tracked_paths) if tracked_paths is not None else _tracked_paths(root)
    findings: list[str] = []

    for relative in sorted(paths):
        path = Path(relative)
        if not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() != relative:
            findings.append(f"invalid repository path: {relative}")
            continue
        source = root / path
        if source.is_symlink() or any((root / p).is_symlink() for p in path.parents if p.parts):
            findings.append(f"forbidden symbolic link: {relative}")
            continue
        if relative in REVIEWED_ASSETS:
            if (
                not source.is_file()
                or source.stat().st_size > MAX_FILE_BYTES
                or hashlib.sha256(source.read_bytes()).hexdigest() != REVIEWED_ASSETS[relative]
            ):
                findings.append(f"unreviewed asset content: {relative}")
            continue
        if path.parts[0] == ".gitee":
            if relative not in ALLOWED_GITEE_FILES:
                findings.append(f"forbidden Gitee metadata path: {relative}")
                continue
        if relative in FORBIDDEN_PATHS or relative.startswith((".github/", "feishu/")):
            findings.append(f"forbidden path: {relative}")
            continue
        if path.parts[0] == "docs" and not _documentation_allowed(relative):
            findings.append(f"forbidden documentation path: {relative}")
            continue
        if path.parts[0] == "benchmarks" and any(
            part.lower() in FORBIDDEN_BENCHMARK_DIRECTORIES for part in path.parts[1:-1]
        ):
            findings.append(f"forbidden benchmark artifact path: {relative}")
            continue
        if path.parts[0] == "tests" and any(marker in relative.lower() for marker in FORBIDDEN_TEST_MARKERS):
            findings.append(f"forbidden real-environment test path: {relative}")
            continue
        if len(path.parts) == 1:
            if relative not in ALLOWED_ROOT_FILES:
                findings.append(f"unexpected root file: {relative}")
                continue
        elif path.parts[0] != ".gitee" and path.parts[0] not in ALLOWED_ROOT_DIRECTORIES:
            findings.append(f"unexpected root directory: {path.parts[0]}")
            continue
        if path.suffix.lower() in FORBIDDEN_ASSET_SUFFIXES and relative != DESKTOP_ENTRY:
            findings.append(f"forbidden binary or web asset: {relative}")
            continue
        if path.name == ".env" or path.suffix.lower() in FORBIDDEN_SECRET_SUFFIXES:
            findings.append(f"forbidden secret-bearing file: {relative}")
            continue

        if path.parts[0] == "ui-desktop" and relative not in DESKTOP_FILES:
            if path.suffix not in DESKTOP_SOURCE_SUFFIXES.get(path.parent.as_posix(), ()):
                findings.append(f"forbidden desktop path: {relative}")
                continue
        if not source.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        if source.stat().st_size > MAX_FILE_BYTES:
            findings.append(f"text file exceeds scan limit: {relative}")
            continue
        try:
            content = source.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            findings.append(f"non-text source: {relative}")
            continue
        if "\x00" in content:
            findings.append(f"non-text source: {relative}")
            continue
        for marker, label in FORBIDDEN_TEXT.items():
            if marker.lower() in content.lower():
                findings.append(f"{label}: {relative}")

    return findings


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    findings = check_public_tree(root)
    if findings:
        for finding in findings:
            print(finding)
        return 1
    print("public release tree: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
