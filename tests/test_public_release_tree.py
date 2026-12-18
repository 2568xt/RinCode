from pathlib import Path

import pytest

from scripts.check_public_tree import check_public_tree


def test_current_tracked_tree_is_publication_safe() -> None:
    assert check_public_tree(Path(__file__).resolve().parents[1]) == []


def test_internal_document_and_private_repository_link_are_rejected(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("internal policy", encoding="utf-8")
    onboarding = tmp_path / "docs" / "onboarding"
    onboarding.mkdir(parents=True)
    (onboarding / "README.md").write_text(
        "https://github.com/" + "Hackerismydream/" + "myna",
        encoding="utf-8",
    )

    findings = check_public_tree(
        tmp_path,
        tracked_paths=["AGENTS.md", "docs/onboarding/README.md"],
    )

    assert "forbidden path: AGENTS.md" in findings
    assert any("private repository reference" in finding for finding in findings)


def test_docs_are_limited_to_onboarding_evaluation_and_public_fixtures(tmp_path: Path) -> None:
    internal = tmp_path / "docs" / "plan" / "roadmap.md"
    internal.parent.mkdir(parents=True)
    internal.write_text("internal", encoding="utf-8")

    assert check_public_tree(tmp_path, tracked_paths=["docs/plan/roadmap.md"]) == [
        "forbidden documentation path: docs/plan/roadmap.md"
    ]


def test_only_public_gitee_contribution_templates_are_allowed(tmp_path: Path) -> None:
    gitee = tmp_path / ".gitee"
    gitee.mkdir()
    issue_template = gitee / "ISSUE_TEMPLATE.zh-CN.md"
    issue_template.write_text("public issue template", encoding="utf-8")
    private_note = gitee / "maintainer-notes.md"
    private_note.write_text("internal", encoding="utf-8")

    assert check_public_tree(
        tmp_path,
        tracked_paths=[
            ".gitee/ISSUE_TEMPLATE.zh-CN.md",
            ".gitee/maintainer-notes.md",
        ],
    ) == ["forbidden Gitee metadata path: .gitee/maintainer-notes.md"]


def test_secret_bearing_file_extensions_are_rejected(tmp_path: Path) -> None:
    key = tmp_path / "tests" / "fixtures" / "live.pem"
    key.parent.mkdir(parents=True)
    key.write_text("not a real key", encoding="utf-8")

    assert check_public_tree(tmp_path, tracked_paths=["tests/fixtures/live.pem"]) == [
        "forbidden secret-bearing file: tests/fixtures/live.pem"
    ]


def test_raw_benchmark_results_and_real_environment_tests_are_rejected(tmp_path: Path) -> None:
    result = tmp_path / "benchmarks" / "new_pack" / "results" / "raw-run.json"
    result.parent.mkdir(parents=True)
    result.write_text("{}", encoding="utf-8")
    real_test = tmp_path / "tests" / "integration" / "test_private_real_provider.py"
    real_test.parent.mkdir(parents=True)
    real_test.write_text("", encoding="utf-8")

    assert check_public_tree(
        tmp_path,
        tracked_paths=[
            "benchmarks/new_pack/results/raw-run.json",
            "tests/integration/test_private_real_provider.py",
        ],
    ) == [
        "forbidden benchmark artifact path: benchmarks/new_pack/results/raw-run.json",
        "forbidden real-environment test path: tests/integration/test_private_real_provider.py",
    ]


def test_desktop_sources_are_scanned_for_private_references(tmp_path: Path) -> None:
    relative = "ui-desktop/src/components/ReviewPanel.tsx"
    source = tmp_path / relative
    source.parent.mkdir(parents=True)
    source.write_text("export const ReviewPanel = () => null", encoding="utf-8")
    assert check_public_tree(tmp_path, [relative]) == []

    source.write_text("https://github.com/" + "Hackerismydream/" + "myna", encoding="utf-8")
    assert check_public_tree(tmp_path, [relative]) == [f"private repository reference: {relative}"]
    source.write_bytes(b"\0unreviewed binary")
    assert check_public_tree(tmp_path, [relative]) == [f"non-text source: {relative}"]


def test_desktop_html_entry_is_scanned_like_source(tmp_path: Path) -> None:
    relative = "ui-desktop/index.html"
    entry = tmp_path / relative
    entry.parent.mkdir()
    entry.write_text("<main></main>", encoding="utf-8")
    assert check_public_tree(tmp_path, [relative]) == []
    entry.write_text("https://github.com/" + "Hackerismydream/" + "myna", encoding="utf-8")
    assert check_public_tree(tmp_path, [relative]) == [f"private repository reference: {relative}"]
    entry.write_bytes(b"\xff\xfe")
    assert check_public_tree(tmp_path, [relative]) == [f"non-text source: {relative}"]


@pytest.mark.parametrize(
    "relative",
    [
        "docs/brand/draft.md",
        "docs/desktop/meeting.md",
        "docs/desktop/unreviewed.png",
        "ui-desktop/assets/new-icon.icns",
        "ui-desktop/src/private.pem",
        "ui-desktop/src/components/dump.json",
        "ui-desktop/src/private/notes.ts",
        "ui-desktop/out/verification/report.html",
        "ui-desktop/dist/electron/build-metadata.json",
        "ui-desktop/electron/tests/trace.png",
        "ui-desktop/node_modules/example/src/index.ts",
        "ui-desktop/another-entry.html",
    ],
)
def test_desktop_paths_do_not_allow_reports_private_material_or_build_output(tmp_path: Path, relative: str) -> None:
    target = tmp_path / relative
    target.parent.mkdir(parents=True)
    target.write_text("not distributable", encoding="utf-8")
    findings = check_public_tree(tmp_path, [relative])
    assert len(findings) == 1
    assert findings[0].endswith(relative)


@pytest.mark.parametrize("relative", ["docs/desktop/welcome.png", "docs/brand/mark.svg", "ui-desktop/assets/icon.icns"])
def test_reviewed_assets_must_match_both_path_and_content(tmp_path: Path, relative: str) -> None:
    target = tmp_path / relative
    target.parent.mkdir(parents=True)
    source = Path(__file__).resolve().parents[1] / relative
    target.write_bytes(source.read_bytes())
    assert check_public_tree(tmp_path, [relative]) == []
    target.write_bytes(b"replaced with unrelated asset")
    assert check_public_tree(tmp_path, [relative]) == [f"unreviewed asset content: {relative}"]


def test_desktop_sources_cannot_link_outside_the_source_tree(tmp_path: Path) -> None:
    relative = "ui-desktop/electron/main.cjs"
    source = tmp_path / relative
    source.parent.mkdir(parents=True)
    path = tmp_path / "private"
    path.write_text("test", encoding="utf-8")
    source.symlink_to(path)
    assert check_public_tree(tmp_path, [relative]) == [f"forbidden symbolic link: {relative}"]
