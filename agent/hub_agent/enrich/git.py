"""Git directory, branch and last-commit detection."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from hub_agent.models import ProjectState

_GITDIR_PREFIX = "gitdir:"
_HEAD_REF_PREFIX = "ref: refs/heads/"
_DETACHED_HEAD_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_REFLOG_LINE_RE = re.compile(
    r"^[0-9a-fA-F]{40,64} [0-9a-fA-F]{40,64} .+?> (\d{9,11}) [-+]\d{4}\t(.*)$"
)
_REFLOG_TAIL_LINES = 8


def _git_dir(approot: Path) -> Path | None:
    """Return the git directory for a normal repo, worktree or submodule."""
    dot_git = approot / ".git"
    try:
        if dot_git.is_dir():
            return dot_git
        if not dot_git.is_file():
            return None
        text = dot_git.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    lines = text.splitlines()
    first = lines[0].strip() if lines else ""
    if not first.startswith(_GITDIR_PREFIX):
        return None
    target = first[len(_GITDIR_PREFIX) :].strip()
    if not target:
        return None
    gitdir = Path(target)
    return gitdir if gitdir.is_absolute() else approot / gitdir


def read_git_branch(approot: Path) -> str:
    """Read the current branch from ``.git/HEAD``; never raises.

    A detached HEAD is reported as the first seven characters of its SHA.
    Only HEAD is ever read, even for worktrees whose ``.git`` is a file.
    """
    try:
        gitdir = _git_dir(approot)
        if gitdir is None:
            return ""
        head = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""
    if head.startswith(_HEAD_REF_PREFIX):
        return head[len(_HEAD_REF_PREFIX) :].strip()
    if _DETACHED_HEAD_RE.match(head):
        return head[:7]
    return ""


def apply_git_branch(state: ProjectState, branch: str) -> ProjectState:
    """Apply a detected git branch to ``state``."""
    return state.model_copy(update={"branch": branch})


def _reflog_tail(path: Path) -> bytes:
    """Return the last chunks of a reflog without reading the whole file."""
    with path.open("rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        window = min(size, 16384)
        handle.seek(size - window)
        return handle.read()


def read_last_commit(approot: Path) -> str | None:
    """Read the timestamp of the last commit from ``.git/logs/HEAD``.

    The reflog is append-only, so only its tail is read; the last line whose
    message starts with ``commit`` provides the ISO 8601 UTC timestamp. Any
    commit through the normal git CLI refreshes this file, including on a
    detached HEAD. Branches unrelated to ``HEAD`` (bare clones, other refs) are
    ignored on purpose. Never raises and never returns user file contents.
    """
    try:
        gitdir = _git_dir(approot)
        if gitdir is None:
            return None
        tail = _reflog_tail(gitdir / "logs" / "HEAD")
    except (OSError, UnicodeDecodeError):
        return None
    lines = tail.splitlines()[-_REFLOG_TAIL_LINES:]
    for raw in reversed(lines):
        line = raw.decode("utf-8", "replace")
        match = _REFLOG_LINE_RE.match(line)
        if match is None or not match.group(2).startswith(
            ("commit", "commit (initial)", "commit (amend)")
        ):
            continue
        try:
            stamp = datetime.fromtimestamp(int(match.group(1)), tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
        return stamp.isoformat()
    return None


def apply_last_commit(state: ProjectState, last_commit_at: str | None) -> ProjectState:
    """Apply a detected last commit timestamp to ``state``."""
    if last_commit_at is None:
        return state
    return state.model_copy(update={"last_commit_at": last_commit_at})
