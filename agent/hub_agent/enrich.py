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
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Protocol
from urllib.parse import urlsplit

import yaml

from hub_agent.config import AgentSettings
from hub_agent.models import ProjectState, ServiceState
from hub_agent.registry import RegistryEntry

logger = logging.getLogger("hub_agent.enrich")

DESCRIBE_TIMEOUT_SECONDS = 30.0
DEFAULT_DESCRIBE_TTL_SECONDS = 600.0
DEFAULT_FILES_TTL_SECONDS = 600.0
CONFIG_RELATIVE_PATH = Path(".ddev") / "config.yaml"

type FileStat = tuple[str, int, int] | None
type FileSignature = tuple[FileStat, FileStat, FileStat, FileStat, FileStat]

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

_CMS_PACKAGES: tuple[tuple[str, str], ...] = (
    ("drupal/core-recommended", "Drupal"),
    ("drupal/core", "Drupal"),
    ("laravel/framework", "Laravel"),
)
_WORDPRESS_VERSION_RE = re.compile(r"""\$wp_version\s*=\s*['"]([^'"]+)""")
_GITDIR_PREFIX = "gitdir:"
_HEAD_REF_PREFIX = "ref: refs/heads/"
_DETACHED_HEAD_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_REFLOG_LINE_RE = re.compile(
    r"^[0-9a-fA-F]{40,64} [0-9a-fA-F]{40,64} .+?> (\d{9,11}) [-+]\d{4}\t(.*)$"
)
_REFLOG_TAIL_LINES = 8


class DescribeError(Exception):
    """Raised when ``ddev describe`` cannot be run or parsed."""


class ConfigError(Exception):
    """Raised when ``.ddev/config.yaml`` is not a usable YAML mapping."""


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _as_optional_str(value: object) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _as_mapping(value: object) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    return {}


def _as_str_sequence(value: object) -> list[str]:
    if isinstance(value, str) or not isinstance(value, Sequence):
        return []
    return [item for item in value if isinstance(item, str)]


def _prefer(new: str, old: str) -> str:
    return new if new else old


def _database_string(db_type: object, db_version: object) -> str:
    type_text = _as_str(db_type).strip()
    version_text = _as_str(db_version).strip()
    if type_text and version_text:
        return f"{type_text} {version_text}"
    return type_text or version_text


def _database_from_config(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    block = _as_mapping(value)
    if not block:
        return ""
    return _database_string(block.get("type"), block.get("version"))


def _url_host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _dedupe_urls(candidates: Sequence[object]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in candidates:
        url = _as_optional_str(item)
        if url is None or url in seen:
            continue
        seen.add(url)
        ordered.append(url)
    return ordered


def _prefer_public_urls(urls: list[str]) -> list[str]:
    """Drop unusable loopback URLs only when a remote-friendly URL exists."""
    public = [url for url in urls if _url_host(url) not in _LOOPBACK_HOSTS]
    return public if public else urls


def _service_ports(block: Mapping[str, object]) -> list[str]:
    mapping = block.get("host_ports_mapping")
    if isinstance(mapping, str) or not isinstance(mapping, Sequence):
        return []
    ports: list[str] = []
    for item in mapping:
        entry = _as_mapping(item)
        exposed = _as_str(entry.get("exposed_port"))
        host = _as_str(entry.get("host_port"))
        if exposed and host:
            ports.append(f"{exposed}:{host}")
    return ports


class DescribeRunner(Protocol):
    """Runs ``ddev describe -j`` for one project approot."""

    async def run(self, approot: Path) -> str: ...


class DefaultDescribeRunner:
    """Read-only describe runner using ``asyncio.create_subprocess_exec``."""

    def __init__(
        self,
        settings: AgentSettings,
        timeout: float = DESCRIBE_TIMEOUT_SECONDS,
    ) -> None:
        self._settings = settings
        self._timeout = timeout

    async def run(self, approot: Path) -> str:
        process: asyncio.subprocess.Process | None = None
        try:
            process = await asyncio.create_subprocess_exec(
                self._settings.ddev_binary,
                "describe",
                "-j",
                cwd=str(approot),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=self._timeout,
            )
        except TimeoutError as exc:
            if process is not None:
                with suppress(ProcessLookupError):
                    process.kill()
                with suppress(ProcessLookupError):
                    await process.wait()
            raise DescribeError("ddev describe timed out") from exc
        except OSError as exc:
            raise DescribeError(f"ddev describe failed to start ({type(exc).__name__})") from exc

        if process.returncode != 0:
            detail = stderr.decode("utf-8", "replace").strip()[:200]
            raise DescribeError(f"ddev describe exited {process.returncode}: {detail}")
        return stdout.decode("utf-8", "replace")


def parse_describe_json(text: str) -> Mapping[str, object]:
    """Parse ``ddev describe -j`` output, accepting the ``{"raw": {...}}`` wrapper."""
    try:
        loaded: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DescribeError("invalid describe JSON") from exc

    if isinstance(loaded, Mapping) and "raw" in loaded:
        loaded = loaded["raw"]
    if not isinstance(loaded, Mapping):
        raise DescribeError("describe payload must be a mapping")
    return loaded


@dataclass(frozen=True, slots=True)
class DescribeFields:
    """Normalised subset of a ``ddev describe`` payload."""

    type: str = ""
    docroot: str = ""
    php_version: str = ""
    webserver: str = ""
    database: str = ""
    urls: tuple[str, ...] = ()
    mailpit_url: str | None = None
    services: tuple[ServiceState, ...] = ()
    router_status: str | None = None
    raw: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))


def _describe_services(raw: Mapping[str, object]) -> tuple[ServiceState, ...]:
    services_map = _as_mapping(raw.get("services"))
    described: list[ServiceState] = []
    for name in sorted(services_map):
        block = _as_mapping(services_map[name])
        url = (
            None
            if name == "web"
            else _as_optional_str(block.get("https_url") or block.get("http_url"))
        )
        described.append(
            ServiceState(
                name=name,
                service=name,
                status=_as_str(block.get("status")),
                health=None,
                url=url,
                ports=_service_ports(block),
            )
        )
    return tuple(described)


def fields_from_describe(raw: Mapping[str, object]) -> DescribeFields:
    """Extract the fields the hub exposes from a raw describe mapping."""
    primary_urls = [
        raw.get("httpsurl"),
        raw.get("httpurl"),
        *_as_str_sequence(raw.get("urls")),
    ]
    urls = _prefer_public_urls(_dedupe_urls(primary_urls))
    mailpit = _as_optional_str(raw.get("mailpit_https_url")) or _as_optional_str(
        raw.get("mailpit_url")
    )
    return DescribeFields(
        type=_as_str(raw.get("type")),
        docroot=_as_str(raw.get("docroot")),
        php_version=_as_str(raw.get("php_version")),
        webserver=_as_str(raw.get("webserver_type")),
        database=_database_string(raw.get("database_type"), raw.get("database_version")),
        urls=tuple(urls),
        mailpit_url=mailpit,
        services=_describe_services(raw),
        router_status=_as_optional_str(raw.get("router_status")),
        raw=MappingProxyType(dict(raw)),
    )


@dataclass(frozen=True, slots=True)
class ConfigFields:
    """Static information read from ``.ddev/config.yaml``."""

    type: str = ""
    docroot: str = ""
    php_version: str = ""
    webserver: str = ""
    database: str = ""
    nodejs_version: str = ""
    router_disabled: bool = False
    raw: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))


def parse_project_config(text: str) -> ConfigFields:
    """Parse ``.ddev/config.yaml``; tolerate missing fields, reject bad YAML."""
    try:
        loaded: object = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError("invalid project config YAML") from exc

    if loaded is None:
        return ConfigFields()
    if not isinstance(loaded, Mapping):
        raise ConfigError("project config must be a mapping")

    return ConfigFields(
        type=_as_str(loaded.get("type")),
        docroot=_as_str(loaded.get("docroot")),
        php_version=_as_str(loaded.get("php_version")),
        webserver=_as_str(loaded.get("webserver_type")) or _as_str(loaded.get("webserver")),
        database=_database_from_config(loaded.get("database")),
        nodejs_version=_as_str(loaded.get("nodejs_version")),
        router_disabled=loaded.get("router_disabled") is True,
        raw=MappingProxyType(dict(loaded)),
    )


def read_project_config(entry: RegistryEntry) -> ConfigFields | None:
    """Read ``entry.approot/.ddev/config.yaml``; ``None`` when absent or invalid."""
    approot = entry.approot
    if approot is None:
        return None
    path = approot / CONFIG_RELATIVE_PATH
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        return parse_project_config(text)
    except ConfigError:
        return None


def _merge_services(
    existing: Sequence[ServiceState],
    described: Sequence[ServiceState],
) -> list[ServiceState]:
    merged: dict[str, ServiceState] = {}
    for service in existing:
        merged[service.service or service.name] = service
    for service in described:
        key = service.service or service.name
        current = merged.get(key)
        if current is None:
            merged[key] = service
            continue
        merged[key] = current.model_copy(
            update={
                "status": service.status or current.status,
                "health": current.health,
                "url": service.url if service.url is not None else current.url,
                "ports": list(service.ports) if service.ports else list(current.ports),
            }
        )
    return sorted(merged.values(), key=lambda item: (item.service or item.name, item.name))


def apply_describe(state: ProjectState, fields: DescribeFields) -> ProjectState:
    """Merge describe fields into ``state`` without touching status or metrics."""
    return state.model_copy(
        update={
            "type": _prefer(fields.type, state.type),
            "docroot": _prefer(fields.docroot, state.docroot),
            "php_version": _prefer(fields.php_version, state.php_version),
            "webserver": _prefer(fields.webserver, state.webserver),
            "database": _prefer(fields.database, state.database),
            "urls": list(fields.urls) if fields.urls else list(state.urls),
            "mailpit_url": fields.mailpit_url
            if fields.mailpit_url is not None
            else state.mailpit_url,
            "services": _merge_services(state.services, fields.services),
        }
    )


def apply_config(state: ProjectState, fields: ConfigFields) -> ProjectState:
    """Merge static config fields into ``state`` without touching URLs or services."""
    return state.model_copy(
        update={
            "type": _prefer(fields.type, state.type),
            "docroot": _prefer(fields.docroot, state.docroot),
            "php_version": _prefer(fields.php_version, state.php_version),
            "webserver": _prefer(fields.webserver, state.webserver),
            "database": _prefer(fields.database, state.database),
        }
    )


@dataclass(frozen=True, slots=True)
class CmsInfo:
    """CMS name and version detected from the project files (SPECS §5.4.6)."""

    name: str = ""
    version: str = ""


type FileReadResult = tuple[CmsInfo, str, str | None]
type FileCacheEntry = tuple[FileSignature, CmsInfo, str, str | None, float]


def _read_confined(path: Path, root: Path) -> str | None:
    """Read ``path`` only when its real path stays inside ``root``.

    Resolving the path rejects symlinks that escape the project approot, and
    the caller only ever targets the well-known names of SPECS §5.4.6.
    """
    try:
        resolved_root = root.resolve(strict=False)
        resolved = path.resolve(strict=False)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_relative_to(resolved_root):
        return None
    try:
        return resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _clean_version(value: str) -> str:
    """Strip the optional Composer ``v`` prefix from a version string."""
    version = value.strip()
    if len(version) > 1 and version[0] in "vV" and version[1].isdigit():
        return version[1:]
    return version


def _composer_versions(payload: Mapping[str, object]) -> dict[str, str]:
    versions: dict[str, str] = {}
    for key in ("packages", "packages-dev"):
        block = payload.get(key)
        if isinstance(block, str) or not isinstance(block, Sequence):
            continue
        for item in block:
            package = _as_mapping(item)
            name = _as_str(package.get("name"))
            if name and name not in versions:
                versions[name] = _as_str(package.get("version"))
    return versions


def _wordpress_info(approot: Path, docroot: str) -> CmsInfo:
    candidates = [approot / "wp-includes" / "version.php"]
    if docroot:
        candidates.insert(0, approot / docroot / "wp-includes" / "version.php")
    for candidate in candidates:
        text = _read_confined(candidate, approot)
        if text is None:
            continue
        match = _WORDPRESS_VERSION_RE.search(text)
        if match:
            return CmsInfo(name="WordPress", version=match.group(1).strip())
    return CmsInfo()


def read_cms_info(approot: Path, docroot: str = "") -> CmsInfo:
    """Detect the CMS and its version from ``composer.lock`` or WordPress.

    ``composer.lock`` is checked first (Drupal recommended, Drupal core,
    Laravel, in that order), then ``wp-includes/version.php`` under the
    approot and the DDEV docroot. Missing, unreadable or invalid files yield
    ``CmsInfo("", "")``; this function never raises.
    """
    try:
        text = _read_confined(approot / "composer.lock", approot)
        if text is not None:
            try:
                payload: object = json.loads(text)
            except json.JSONDecodeError:
                payload = None
            if isinstance(payload, Mapping):
                versions = _composer_versions(payload)
                for package, name in _CMS_PACKAGES:
                    if package in versions:
                        return CmsInfo(name=name, version=_clean_version(versions[package]))
        return _wordpress_info(approot, docroot)
    except Exception:
        return CmsInfo()


def apply_cms(state: ProjectState, cms: CmsInfo) -> ProjectState:
    """Apply a detected CMS to ``state``."""
    return state.model_copy(update={"cms": cms.name, "cms_version": cms.version})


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


class EnrichmentService:
    """Async enrichment facade called by the background loop."""

    def __init__(
        self,
        settings: AgentSettings,
        runner: DescribeRunner | None = None,
        config_reader: Callable[[RegistryEntry], ConfigFields | None] = read_project_config,
        describe_ttl_seconds: float = DEFAULT_DESCRIBE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        files_ttl_seconds: float = DEFAULT_FILES_TTL_SECONDS,
    ) -> None:
        self._settings = settings
        self._runner: DescribeRunner = DefaultDescribeRunner(settings) if runner is None else runner
        self._config_reader = config_reader
        self._describe_ttl_seconds = describe_ttl_seconds
        self._clock = clock
        self._cache: dict[str, tuple[DescribeFields, float]] = {}
        self._files_ttl_seconds = files_ttl_seconds
        self._files_cache: dict[str, FileCacheEntry] = {}

    def should_describe(self, name: str) -> bool:
        """Return whether the cached describe for ``name`` is missing or expired."""
        cached = self._cache.get(name)
        if cached is None:
            return True
        _, timestamp = cached
        return self._clock() - timestamp >= self._describe_ttl_seconds

    def invalidate(self, name: str) -> None:
        """Forget the cached describe payload for one project."""
        self._cache.pop(name, None)

    async def enrich(
        self,
        entry: RegistryEntry,
        state: ProjectState,
        *,
        force: bool = False,
        include_describe: bool = True,
        refresh_files: bool = False,
    ) -> ProjectState:
        """Return an enriched copy of ``state``; never raises.

        ``force`` bypasses the describe TTL. ``include_describe=False`` never
        spawns ``ddev describe`` and applies a cached payload when present, or
        ``.ddev/config.yaml`` otherwise. ``refresh_files`` bypasses the
        filesystem signature cache.
        """
        try:
            if state.status != "running":
                enriched = self._apply_config(entry, state)
            else:
                enriched = await self._enrich_running(
                    entry,
                    state,
                    force=force,
                    include_describe=include_describe,
                )
        except Exception as exc:
            logger.warning("enrichment failed for %s (%s)", entry.name, type(exc).__name__)
            enriched = state
        return await self._apply_filesystem(entry, enriched, refresh_files=refresh_files)

    async def _apply_filesystem(
        self,
        entry: RegistryEntry,
        state: ProjectState,
        *,
        refresh_files: bool = False,
    ) -> ProjectState:
        """Read CMS version, git branch and last commit off the event loop.

        The per-project signature (``mtime_ns`` and size of the relevant
        files) plus a TTL decides whether the expensive reads can be skipped.
        The cache is only mutated here, on the event loop.
        """
        approot = entry.approot
        if approot is None:
            return state
        cached = self._files_cache.get(entry.name)
        allow_reuse = (
            cached is not None
            and not refresh_files
            and self._clock() - cached[4] < self._files_ttl_seconds
        )
        try:
            signature, fresh = await asyncio.to_thread(
                _load_project_files,
                approot,
                entry.docroot or "",
                None if cached is None else cached[0],
                allow_reuse,
            )
        except Exception as exc:
            logger.warning(
                "filesystem enrichment failed for %s (%s)",
                entry.name,
                type(exc).__name__,
            )
            return state
        if fresh is None:
            if cached is None:
                return state
            cms, branch, last_commit = cached[1], cached[2], cached[3]
        else:
            cms, branch, last_commit = fresh
            self._files_cache[entry.name] = (
                signature,
                cms,
                branch,
                last_commit,
                self._clock(),
            )
        enriched = state
        if cms.name:
            enriched = apply_cms(enriched, cms)
        if branch:
            enriched = apply_git_branch(enriched, branch)
        return apply_last_commit(enriched, last_commit)

    async def _enrich_running(
        self,
        entry: RegistryEntry,
        state: ProjectState,
        *,
        force: bool,
        include_describe: bool,
    ) -> ProjectState:
        cached = self._cache.get(entry.name)
        if not include_describe:
            if cached is not None:
                return apply_describe(state, cached[0])
            return self._apply_config(entry, state)

        if not force and not self.should_describe(entry.name) and cached is not None:
            return apply_describe(state, cached[0])

        approot = entry.approot
        if approot is not None:
            try:
                text = await self._runner.run(approot)
                fields = fields_from_describe(parse_describe_json(text))
            except Exception as exc:
                logger.warning(
                    "describe failed for %s (%s); using config",
                    entry.name,
                    type(exc).__name__,
                )
            else:
                self._cache[entry.name] = (fields, self._clock())
                return apply_describe(state, fields)

        return self._apply_config(entry, state)

    def _apply_config(self, entry: RegistryEntry, state: ProjectState) -> ProjectState:
        try:
            fields = self._config_reader(entry)
        except Exception as exc:
            logger.warning(
                "config read failed for %s (%s)",
                entry.name,
                type(exc).__name__,
            )
            return state
        if fields is None:
            return state
        return apply_config(state, fields)
