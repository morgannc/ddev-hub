"""Project registry: ``project_list.yaml`` parser, watcher and ddev fallback.

The registry is the read-only host copy mounted at
``settings.host_config_dir/project_list.yaml`` (SPECS §5.1, §5.4.1). Parsing is
pure and tolerant: unknown fields are kept verbatim, non-mapping entries are
skipped and a malformed file raises :class:`RegistryParseError` so the caller
can fall back to ``ddev list -j``.

Reading the registry never validates project names; that stays in
``security.py``. The watcher runs in the background, never lets an exception
escape and reports changes through the optional ``on_change`` callback.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

import yaml

from hub_agent.config import REGISTRY_FILENAME, AgentSettings

logger = logging.getLogger("hub_agent.registry")

DDEV_LIST_TIMEOUT_SECONDS = 30.0
POLL_INTERVAL_SECONDS = 60.0
REGISTRY_DEBOUNCE_MS = 500
REGISTRY_STEP_MS = 50


class RegistryParseError(Exception):
    """Raised when registry or ddev payload cannot be parsed."""


@dataclass(frozen=True, slots=True)
class RegistryEntry:
    """One project as declared by the registry or ``ddev list``."""

    name: str
    approot: Path | None
    docroot: str | None
    type: str | None
    outside_root: bool
    raw: Mapping[str, object]


type RegistrySnapshot = Mapping[str, RegistryEntry]

FallbackLoader = Callable[[], Awaitable[dict[str, RegistryEntry]]]
ChangeCallback = Callable[[RegistrySnapshot], Awaitable[None]]


def _optional_str(value: object) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _coerce_path(value: object) -> Path | None:
    if isinstance(value, Path):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            return Path(stripped)
    return None


def _is_outside_root(approot: Path | None, projects_root: Path) -> bool:
    """A missing, relative or out-of-tree approot cannot be acted on."""
    if approot is None or not approot.is_absolute():
        return True
    root = projects_root.resolve(strict=False)
    resolved = approot.resolve(strict=False)
    return not resolved.is_relative_to(root)


def _make_entry(name: str, data: Mapping[str, object], projects_root: Path) -> RegistryEntry:
    approot = _coerce_path(data.get("approot"))
    return RegistryEntry(
        name=name,
        approot=approot,
        docroot=_optional_str(data.get("docroot")),
        type=_optional_str(data.get("type")),
        outside_root=_is_outside_root(approot, projects_root),
        raw=MappingProxyType(dict(data)),
    )


def parse_registry_yaml(text: str, projects_root: Path) -> dict[str, RegistryEntry]:
    """Parse the ``name -> {approot, ...}`` registry map.

    An empty document is a valid empty registry. Any other shape raises
    :class:`RegistryParseError`.
    """
    try:
        loaded: object = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RegistryParseError("invalid registry YAML") from exc

    if loaded is None:
        return {}
    if not isinstance(loaded, Mapping):
        raise RegistryParseError("registry root must be a mapping")

    entries: dict[str, RegistryEntry] = {}
    for name, value in loaded.items():
        if not isinstance(name, str) or not name.strip():
            continue
        if not isinstance(value, Mapping):
            continue
        entries[name] = _make_entry(name, value, projects_root)
    return entries


def parse_ddev_list_json(text: str, projects_root: Path) -> dict[str, RegistryEntry]:
    """Parse ``ddev list -j`` output, tolerating missing and unknown fields."""
    try:
        loaded: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RegistryParseError("invalid ddev list JSON") from exc

    # Recent DDEV versions wrap the list in a log record: {"raw": [...]}.
    if isinstance(loaded, Mapping) and "raw" in loaded:
        loaded = loaded["raw"]

    if loaded is None:
        return {}
    if not isinstance(loaded, list):
        raise RegistryParseError("ddev list payload must be a list")

    entries: dict[str, RegistryEntry] = {}
    for item in loaded:
        if not isinstance(item, Mapping):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        entries[name] = _make_entry(name, item, projects_root)
    return entries


class ProjectRegistry:
    """In-memory registry cache fed by the host file and a ddev fallback."""

    def __init__(
        self,
        settings: AgentSettings,
        fallback_loader: FallbackLoader | None = None,
        watch_dir: Path | None = None,
    ) -> None:
        self._settings = settings
        self._fallback_loader = fallback_loader
        self._watch_dir = watch_dir if watch_dir is not None else settings.host_config_dir
        self._snapshot: dict[str, RegistryEntry] = {}
        self._refresh_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

        # Integration point: async callback receiving a copy
        # of the new snapshot. Setting it is optional.
        self.on_change: ChangeCallback | None = None

    def snapshot(self) -> dict[str, RegistryEntry]:
        """Return a copy so callers cannot mutate the cache."""
        return dict(self._snapshot)

    async def refresh(self) -> dict[str, RegistryEntry]:
        """Reload the registry; fall back to ``ddev list -j`` when needed."""
        async with self._refresh_lock:
            path = self._settings.registry_file
            entries: dict[str, RegistryEntry]
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                logger.warning(
                    "registry unreadable at %s (%s); using fallback",
                    path,
                    type(exc).__name__,
                )
                entries = await self._load_fallback()
            else:
                try:
                    entries = parse_registry_yaml(text, self._settings.projects_root)
                except RegistryParseError as exc:
                    logger.warning(
                        "registry invalid at %s (%s); using fallback",
                        path,
                        exc,
                    )
                    entries = await self._load_fallback()
            self._snapshot = dict(entries)
            return dict(self._snapshot)

    async def _load_fallback(self) -> dict[str, RegistryEntry]:
        if self._fallback_loader is None:
            return await self._load_from_ddev_list()
        try:
            entries = await self._fallback_loader()
        except Exception as exc:
            logger.warning("registry fallback loader failed (%s)", type(exc).__name__)
            return {}
        return dict(entries)

    async def _load_from_ddev_list(self) -> dict[str, RegistryEntry]:
        """Read-only fallback: the only ddev call in this task."""
        process: asyncio.subprocess.Process | None = None
        try:
            process = await asyncio.create_subprocess_exec(
                self._settings.ddev_binary,
                "list",
                "-j",
                cwd=str(self._settings.approot),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=DDEV_LIST_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            if process is not None:
                process.kill()
                with suppress(ProcessLookupError):
                    await process.wait()
            logger.warning("registry fallback: ddev list timed out")
            return {}
        except Exception as exc:
            logger.warning("registry fallback: ddev list failed (%s)", type(exc).__name__)
            return {}

        if process.returncode != 0:
            detail = stderr.decode("utf-8", "replace").strip()[:200]
            logger.warning(
                "registry fallback: ddev list exited %s: %s",
                process.returncode,
                detail,
            )
            return {}

        try:
            return parse_ddev_list_json(
                stdout.decode("utf-8", "replace"),
                self._settings.projects_root,
            )
        except RegistryParseError as exc:
            logger.warning("registry fallback: unparsable ddev list (%s)", exc)
            return {}

    def start(self) -> None:
        """Start the background watcher if it is not already running."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._watch_loop(), name="hub-registry-watch")

    def stop(self) -> None:
        """Request a watcher stop; await :meth:`wait_closed` for full cleanup."""
        self._stop_event.set()
        task = self._task
        if task is not None and not task.done():
            task.cancel()

    async def wait_closed(self) -> None:
        """Wait for the watcher task to finish, suppressing its cancellation."""
        task = self._task
        self._task = None
        if task is None:
            return
        with suppress(asyncio.CancelledError):
            await task

    async def _watch_loop(self) -> None:
        try:
            await self._watch_with_awatch()
        except asyncio.CancelledError:
            raise
        except (ImportError, OSError, RuntimeError) as exc:
            logger.warning(
                "registry watcher unavailable (%s); polling every %ss",
                type(exc).__name__,
                int(POLL_INTERVAL_SECONDS),
            )
            await self._poll_safely()
        except Exception:
            logger.exception("registry watcher crashed; polling instead")
            await self._poll_safely()

    async def _watch_with_awatch(self) -> None:
        from watchfiles import awatch

        async for changes in awatch(
            self._watch_dir,
            debounce=REGISTRY_DEBOUNCE_MS,
            step=REGISTRY_STEP_MS,
            stop_event=self._stop_event,
        ):
            if self._stop_event.is_set():
                return
            if self._touches_registry(changes):
                await self._handle_change()

    async def _poll_safely(self) -> None:
        try:
            await self._poll_loop()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("registry polling loop failed")

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            await self._handle_change()
            if await self._sleep_or_stop(POLL_INTERVAL_SECONDS):
                return

    def _touches_registry(self, changes: Iterable[tuple[object, str]]) -> bool:
        return any(Path(path).name == REGISTRY_FILENAME for _, path in changes)

    async def _handle_change(self) -> None:
        try:
            entries = await self.refresh()
        except Exception:
            logger.exception("registry refresh failed")
            return
        callback = self.on_change
        if callback is None:
            return
        try:
            await callback(entries)
        except Exception:
            logger.exception("registry on_change callback failed")

    async def _sleep_or_stop(self, seconds: float) -> bool:
        with suppress(TimeoutError):
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)
        return self._stop_event.is_set()
