"""Async enrichment facade called by the background loop."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from hub_agent.config import AgentSettings
from hub_agent.models import ProjectState
from hub_agent.registry import RegistryEntry

from . import _load_project_files
from .cache import DEFAULT_DESCRIBE_TTL_SECONDS, DEFAULT_FILES_TTL_SECONDS, FileCacheEntry
from .cms import apply_cms
from .describe import (
    ConfigFields,
    DefaultDescribeRunner,
    DescribeFields,
    DescribeRunner,
    apply_config,
    apply_describe,
    fields_from_describe,
    parse_describe_json,
    read_project_config,
)
from .git import apply_git_branch, apply_last_commit

logger = logging.getLogger("hub_agent.enrich")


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
