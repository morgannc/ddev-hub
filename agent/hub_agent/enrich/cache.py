"""Filesystem signatures and the per-project file-read cache."""

from __future__ import annotations

import os
from pathlib import Path

from .cms import CmsInfo, read_cms_info
from .common import _read_confined as _read_confined
from .git import _git_dir, read_git_branch, read_last_commit

DEFAULT_DESCRIBE_TTL_SECONDS = 600.0
DEFAULT_FILES_TTL_SECONDS = 600.0

type FileStat = tuple[str, int, int] | None
type FileSignature = tuple[FileStat, FileStat, FileStat, FileStat, FileStat]
type FileReadResult = tuple[CmsInfo, str, str | None]
type FileCacheEntry = tuple[FileSignature, CmsInfo, str, str | None, float]


def _read_project_files(approot: Path, docroot: str) -> FileReadResult:
    if not approot.is_dir():
        return CmsInfo(), "", None
    return read_cms_info(approot, docroot), read_git_branch(approot), read_last_commit(approot)


def _stat_entry(path: Path) -> FileStat:
    """Return ``(path, mtime_ns, size)`` for ``path`` or ``None`` when absent."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (str(path), stat.st_mtime_ns, stat.st_size)


def _files_signature(approot: Path, docroot: str) -> FileSignature:
    """Fingerprint the files that feed CMS and git enrichment.

    Only ``stat`` metadata is collected, so missing paths stay cheap and never
    raise. ``.git`` may be a directory or a ``gitdir:`` redirect file; the
    resolved HEAD and reflog paths are fingerprinted either way.
    """
    wp_approot = approot / "wp-includes" / "version.php"
    wp_docroot = (approot / docroot / "wp-includes" / "version.php") if docroot else None
    gitdir = _git_dir(approot)
    head = (gitdir / "HEAD") if gitdir is not None else None
    reflog = (gitdir / "logs" / "HEAD") if gitdir is not None else None
    return (
        _stat_entry(approot / "composer.lock"),
        _stat_entry(wp_approot),
        None if wp_docroot is None else _stat_entry(wp_docroot),
        None if head is None else _stat_entry(head),
        None if reflog is None else _stat_entry(reflog),
    )
