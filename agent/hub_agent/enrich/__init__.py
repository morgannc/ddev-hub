"""Project enrichment from ``ddev describe -j``, ``.ddev/config.yaml`` and
well-known project files.

Running projects are described through the DDEV CLI (read-only); stopped
projects only expose the static information available in their
``.ddev/config.yaml``. Parsing is pure and tolerant so the background loop
can call :class:`EnrichmentService` without ever blocking a request
or raising: SPECS §5.4.6.

CMS versions come from ``composer.lock`` / ``wp-includes/version.php`` and the
git branch from ``.git/HEAD``; those reads run in a worker thread, stay
confined to the project approot and never expose file contents.

No command is ever run through a shell and no secret is logged.

The implementation is split by concern under this package; the names below are
re-exported so ``from hub_agent.enrich import X`` stays stable.
"""

from __future__ import annotations

from pathlib import Path

from .cache import (
    DEFAULT_DESCRIBE_TTL_SECONDS,
    DEFAULT_FILES_TTL_SECONDS,
    FileCacheEntry,
    FileReadResult,
    FileSignature,
    FileStat,
    _files_signature,
)
from .cache import (
    _read_project_files as _read_project_files,
)
from .cms import CmsInfo, apply_cms, read_cms_info
from .describe import (
    CONFIG_RELATIVE_PATH,
    DESCRIBE_TIMEOUT_SECONDS,
    ConfigFields,
    DefaultDescribeRunner,
    DescribeFields,
    DescribeRunner,
    apply_config,
    apply_describe,
    fields_from_describe,
    parse_describe_json,
    parse_project_config,
    read_project_config,
)
from .exceptions import ConfigError, DescribeError
from .git import (
    apply_git_branch,
    apply_last_commit,
    read_git_branch,
    read_last_commit,
)


def _load_project_files(
    approot: Path,
    docroot: str,
    cached_signature: FileSignature | None,
    allow_reuse: bool,
) -> tuple[FileSignature, FileReadResult | None]:
    """Fingerprint the project files and re-read them only when needed.

    ``allow_reuse`` is decided on the event loop (fresh cache, no forced
    refresh); the worker still verifies the signature before skipping reads.
    ``None`` as the second element means the caller may keep its cached values.
    """
    signature = _files_signature(approot, docroot)
    if allow_reuse and cached_signature == signature:
        return signature, None
    return signature, _read_project_files(approot, docroot)


from .service import EnrichmentService  # noqa: E402 - needs _load_project_files above

__all__ = [
    "CONFIG_RELATIVE_PATH",
    "DEFAULT_DESCRIBE_TTL_SECONDS",
    "DEFAULT_FILES_TTL_SECONDS",
    "DESCRIBE_TIMEOUT_SECONDS",
    "CmsInfo",
    "ConfigError",
    "ConfigFields",
    "DefaultDescribeRunner",
    "DescribeError",
    "DescribeFields",
    "DescribeRunner",
    "EnrichmentService",
    "FileCacheEntry",
    "FileReadResult",
    "FileSignature",
    "FileStat",
    "apply_cms",
    "apply_config",
    "apply_describe",
    "apply_git_branch",
    "apply_last_commit",
    "fields_from_describe",
    "parse_describe_json",
    "parse_project_config",
    "read_cms_info",
    "read_git_branch",
    "read_last_commit",
    "read_project_config",
]
