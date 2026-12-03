"""Unit tests for git branch detection.

Only ``.git/HEAD`` (directly or through a ``gitdir:`` redirect) is exercised,
using temporary directories; no Docker or ``ddev`` call is made.
"""

from __future__ import annotations

from pathlib import Path

from hub_agent.enrich import (
    apply_git_branch,
    apply_last_commit,
    read_git_branch,
    read_last_commit,
)
from hub_agent.models import ProjectState


def make_approot(tmp_path: Path, name: str = "demo") -> Path:
    path = tmp_path / "projects" / name
    path.mkdir(parents=True)
    return path


def write_git_dir_head(approot: Path, content: str) -> Path:
    gitdir = approot / ".git"
    gitdir.mkdir()
    (gitdir / "HEAD").write_text(content, encoding="utf-8")
    return gitdir


def test_branch_from_ref(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    write_git_dir_head(approot, "ref: refs/heads/main\n")

    assert read_git_branch(approot) == "main"


def test_branch_name_may_contain_slashes(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    write_git_dir_head(approot, "ref: refs/heads/dev/apivideo\n")

    assert read_git_branch(approot) == "dev/apivideo"


def test_detached_head_returns_short_sha(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    write_git_dir_head(approot, "0123456789abcdef0123456789abcdef01234567\n")

    assert read_git_branch(approot) == "0123456"


def test_git_file_with_relative_gitdir(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    (approot / ".git").write_text("gitdir: ../git-meta/worktrees/demo\n", encoding="utf-8")
    gitdir = tmp_path / "projects" / "git-meta" / "worktrees" / "demo"
    gitdir.mkdir(parents=True)
    (gitdir / "HEAD").write_text("ref: refs/heads/feature/worktree\n", encoding="utf-8")

    assert read_git_branch(approot) == "feature/worktree"


def test_git_file_with_absolute_gitdir(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    gitdir = tmp_path / "elsewhere" / "gitdir"
    gitdir.mkdir(parents=True)
    (gitdir / "HEAD").write_text("ref: refs/heads/release\n", encoding="utf-8")
    (approot / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")

    assert read_git_branch(approot) == "release"


def test_absent_git_yields_empty_branch(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)

    assert read_git_branch(approot) == ""
    assert read_git_branch(tmp_path / "missing") == ""


def test_unexpected_head_content_yields_empty_branch(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    write_git_dir_head(approot, "ref: refs/tags/v1.0.0\n")

    assert read_git_branch(approot) == ""


def test_git_file_without_gitdir_line_is_ignored(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    (approot / ".git").write_text("not a gitdir redirect\n", encoding="utf-8")

    assert read_git_branch(approot) == ""


def test_apply_git_branch_updates_only_branch() -> None:
    state = ProjectState(
        name="demo",
        status="running",
        cms="Drupal",
        cms_version="11.0.1",
    )

    enriched = apply_git_branch(state, "dev/apivideo")

    assert enriched.branch == "dev/apivideo"
    assert enriched.cms == "Drupal"
    assert enriched.cms_version == "11.0.1"


def write_reflog(gitdir: Path, lines: list[str]) -> None:
    logs = gitdir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "HEAD").write_text("\n".join(lines) + "\n", encoding="utf-8")


def reflog_line(timestamp: int, message: str) -> str:
    sha = "a" * 40
    parent = "b" * 40
    return f"{sha} {parent} Morgan <morgan@example.com> {timestamp} +0000\t{message}"


def test_last_commit_reads_last_commit_entry(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    gitdir = write_git_dir_head(approot, "ref: refs/heads/main\n")
    write_reflog(
        gitdir,
        [
            reflog_line(1700000000, "commit (initial): first"),
            reflog_line(1700003600, "commit: second"),
            reflog_line(1700007200, "checkout: moving from main to feature"),
        ],
    )

    assert read_last_commit(approot) == "2023-11-14T23:13:20+00:00"


def test_last_commit_skips_non_commit_trailing_entries(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    gitdir = write_git_dir_head(approot, "ref: refs/heads/main\n")
    write_reflog(
        gitdir,
        [
            reflog_line(1700003600, "commit: second"),
            reflog_line(1700007200, "reset: moving to HEAD~1"),
            reflog_line(1700010800, "pull: Fast-forward"),
        ],
    )

    assert read_last_commit(approot) == "2023-11-14T23:13:20+00:00"


def test_last_commit_reads_only_the_tail_of_a_large_reflog(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    gitdir = write_git_dir_head(approot, "ref: refs/heads/main\n")
    lines = [reflog_line(1700000000 + index, f"commit: {index}") for index in range(2000)]
    write_reflog(gitdir, lines)

    assert read_last_commit(approot) == "2023-11-14T22:46:39+00:00"


def test_last_commit_without_reflog_yields_none(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    write_git_dir_head(approot, "ref: refs/heads/main\n")

    assert read_last_commit(approot) is None


def test_last_commit_absent_git_yields_none(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)

    assert read_last_commit(approot) is None
    assert read_last_commit(tmp_path / "missing") is None


def test_last_commit_from_gitdir_file(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    gitdir = tmp_path / "elsewhere" / "gitdir"
    gitdir.mkdir(parents=True)
    (approot / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    write_reflog(gitdir, [reflog_line(1700007200, "commit: worktree")])

    assert read_last_commit(approot) == "2023-11-15T00:13:20+00:00"


def test_apply_last_commit_keeps_state_when_missing() -> None:
    state = ProjectState(name="demo", branch="main")

    assert apply_last_commit(state, None).last_commit_at is None
    enriched = apply_last_commit(state, "2023-11-14T23:46:40+00:00")
    assert enriched.last_commit_at == "2023-11-14T23:46:40+00:00"
    assert enriched.branch == "main"
