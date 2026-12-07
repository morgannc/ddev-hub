"""Project directory sizes (SPECS §5.4.6, §5.2).

The background loop refreshes sizes every 30 minutes. Each project
is walked in a worker thread so the event loop and the HTTP handlers never
block; at most :data:`MAX_CONCURRENT_SIZES` walks run at once. A walk never
follows symlinks and ignores unreadable entries, and one failing project never
prevents the others from being measured.

This module keeps directory sizes separate from ``enrich.py``: sizes are a
self-contained concern with their own TTL and concurrency limit, so keeping
them separate avoids entangling the describe and filesystem enrichment paths.

No shell command (``du``) is used: the pure-Python walk is safer inside the
agent container and behaves identically for the deterministic tests.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from hub_agent.config import AgentSettings
from hub_agent.models import ProjectState
from hub_agent.registry import RegistryEntry

logger = logging.getLogger("hub_agent.sizes")

MAX_CONCURRENT_SIZES = 2
SIZE_TTL_SECONDS = 1800.0

_SIZE_UNITS: tuple[str, ...] = ("B", "KB", "MB", "GB", "TB")


def format_bytes(value: int) -> str:
    """Return a stable technical label such as ``0 B``, ``1.5 KB`` or ``4.2 GB``.

    Units are binary (1024-based) and never translated; negative values are
    clamped to zero.
    """
    size = max(value, 0)
    if size < 1024:
        return f"{size} B"
    amount = float(size)
    index = 0
    while amount >= 1024 and index < len(_SIZE_UNITS) - 1:
        amount /= 1024
        index += 1
    return f"{amount:.1f} {_SIZE_UNITS[index]}"


def compute_directory_size(path: Path) -> int:
    """Sum file sizes under ``path`` without following symlinks.

    The walk is iterative (``os.scandir``), counts each regular file through
    ``stat(follow_symlinks=False)`` and skips any entry it cannot inspect. A
    missing or non-directory path yields zero.
    """
    total = 0
    pending: list[Path] = [path]
    while pending:
        current = pending.pop()
        try:
            iterator = os.scandir(current)
        except OSError:
            continue
        try:
            for entry in iterator:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
        finally:
            iterator.close()
    return total


@dataclass(frozen=True, slots=True)
class SizeInfo:
    """Measured size of one project at a given monotonic timestamp."""

    name: str
    bytes: int
    label: str
    computed_at: float


class SizeService:
    """TTL + concurrency-bounded facade used by the background loop."""

    def __init__(
        self,
        settings: AgentSettings,
        size_fn: Callable[[Path], int] = compute_directory_size,
        ttl_seconds: float = SIZE_TTL_SECONDS,
        max_concurrency: int = MAX_CONCURRENT_SIZES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._size_fn = size_fn
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._cache: dict[str, SizeInfo] = {}

    def should_refresh(self, name: str) -> bool:
        """Return whether the cached size for ``name`` is missing or expired."""
        cached = self._cache.get(name)
        if cached is None:
            return True
        return self._clock() - cached.computed_at >= self._ttl_seconds

    def invalidate(self, name: str) -> None:
        """Forget the cached size for one project."""
        self._cache.pop(name, None)

    async def compute(self, entry: RegistryEntry) -> SizeInfo:
        """Measure one project; missing, outside-root and failed paths yield 0 B."""
        neutral = SizeInfo(
            name=entry.name,
            bytes=0,
            label=format_bytes(0),
            computed_at=self._clock(),
        )
        path = entry.approot
        if path is None or entry.outside_root:
            return neutral
        try:
            exists = await asyncio.to_thread(path.exists)
        except Exception as exc:
            logger.warning(
                "size existence check failed for %s (%s)", entry.name, type(exc).__name__
            )
            return neutral
        if not exists:
            return neutral
        try:
            measured = await asyncio.to_thread(self._size_fn, path)
        except Exception as exc:
            logger.warning("directory size failed for %s (%s)", entry.name, type(exc).__name__)
            return neutral
        size = max(measured, 0)
        return SizeInfo(
            name=entry.name,
            bytes=size,
            label=format_bytes(size),
            computed_at=self._clock(),
        )

    async def refresh(
        self,
        registry: Mapping[str, RegistryEntry],
        *,
        force: bool = False,
        limit: int | None = None,
    ) -> dict[str, SizeInfo]:
        """Refresh project sizes, honouring the TTL unless ``force``.

        ``limit`` bounds how many pending projects are measured in this call so
        a large registry can be walked across several ticks. Pending entries
        beyond the limit are left for later ticks; their cached value, when
        present, is still returned. ``limit=None`` measures every pending
        project. Concurrent walks are capped by the service semaphore. Any
        per-project failure is isolated and logged; this coroutine never raises.
        """
        results: dict[str, SizeInfo] = {}
        pending: list[RegistryEntry] = []
        for name, entry in registry.items():
            if not force and not self.should_refresh(name):
                cached = self._cache.get(name)
                if cached is not None:
                    results[name] = cached
                    continue
            pending.append(entry)

        selected = pending if limit is None else pending[: max(limit, 0)]

        if selected:
            try:
                computed = await asyncio.gather(
                    *(self._compute_limited(entry) for entry in selected)
                )
            except Exception as exc:
                # Defensive: ``_compute_limited`` already isolates failures.
                logger.warning("size refresh failed (%s)", type(exc).__name__)
            else:
                for entry, info in zip(selected, computed, strict=True):
                    self._cache[entry.name] = info
                    results[entry.name] = info

        for name in registry:
            if name not in results:
                cached = self._cache.get(name)
                if cached is not None:
                    results[name] = cached

        return {name: results[name] for name in registry if name in results}

    async def _compute_limited(self, entry: RegistryEntry) -> SizeInfo:
        async with self._semaphore:
            try:
                info = await self.compute(entry)
            except Exception as exc:
                logger.warning(
                    "size computation failed for %s (%s)", entry.name, type(exc).__name__
                )
                info = SizeInfo(
                    name=entry.name,
                    bytes=0,
                    label=format_bytes(0),
                    computed_at=self._clock(),
                )
        return info


def apply_size(state: ProjectState, info: SizeInfo) -> ProjectState:
    """Return ``state`` with both disk fields filled from ``info``."""
    return state.model_copy(update={"disk_bytes": info.bytes, "disk_label": info.label})
