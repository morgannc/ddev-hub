"""In-memory live state fed by the DDEV Hub agent.

The web container never reads Docker or ddev directly: it loads the project
list once with ``GET /v1/projects``, then follows ``GET /v1/events``. This
module keeps that state and the 15-minute metric rings in memory so every
read endpoint can answer without calling the agent.

The event stream is not replayed by the agent: after any failure the loop
reloads the project list before subscribing again, and a periodic
reconciliation re-lists projects so an event emitted between the initial
list and the subscription cannot be lost. Failures never kill the background
task; the next attempt waits for an exponential backoff.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterable
from contextlib import suppress
from copy import deepcopy
from typing import Protocol, cast

from .agent_client import (
    AgentError,
    AgentProtocolError,
    AgentUnavailable,
)
from .config import Settings

logger = logging.getLogger(__name__)

SseEvent = tuple[int, dict[str, object]]

_DEFAULT_RETENTION_SECONDS = 900.0
_DEFAULT_HISTORY_SIZE = 1000
_DEFAULT_BACKOFF_INITIAL = 1.0
_DEFAULT_BACKOFF_MAX = 30.0
_DEFAULT_RECONCILE_INTERVAL = 30.0
_FIRST_RECONCILE_INTERVAL = 1.0
_SUBSCRIBER_QUEUE_SIZE = 256

Sleep = Callable[[float], Awaitable[None]]


class AgentSource(Protocol):
    """The subset of :class:`~hub_web.agent_client.AgentClient` used here."""

    async def list_projects(self) -> list[dict[str, object]]:
        """Return the cached project list."""
        ...

    def stream_events(self) -> AsyncIterator[dict[str, object]]:
        """Yield agent events until the stream ends or fails."""
        ...


def _object_dict(value: object) -> dict[str, object] | None:
    """Return ``value`` when it is a JSON object, else ``None``."""
    if isinstance(value, dict):
        return cast("dict[str, object]", value)
    return None


class LiveState:
    """Projects and metric rings remembered between agent events."""

    def __init__(
        self,
        settings: Settings,
        client: AgentSource,
        excluded_projects: set[str] | None = None,
        *,
        retention_seconds: float = _DEFAULT_RETENTION_SECONDS,
        history_size: int = _DEFAULT_HISTORY_SIZE,
        backoff_initial: float = _DEFAULT_BACKOFF_INITIAL,
        backoff_max: float = _DEFAULT_BACKOFF_MAX,
        reconcile_interval: float = _DEFAULT_RECONCILE_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._client = client
        self._projects: dict[str, dict[str, object]] = {}
        self._self_name: str | None = None
        self._excluded: set[str] = set(excluded_projects) if excluded_projects else set()
        self._host_samples: deque[tuple[float, dict[str, object]]] = deque()
        self._project_samples: dict[str, deque[tuple[float, dict[str, object]]]] = {}
        self._event_id = 0
        self._history: deque[SseEvent] = deque(maxlen=history_size)
        self._subscribers: set[asyncio.Queue[SseEvent]] = set()
        self._connected = False
        self._task: asyncio.Task[None] | None = None
        self._reconcile_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._connected_event = asyncio.Event()
        self._state_lock = asyncio.Lock()
        self._load_lock = asyncio.Lock()
        self._mutation_revision = 0
        self._event_mutations: dict[str, int] = {}
        self._self_name_revision = 0
        self._retention_seconds = retention_seconds
        self._backoff_initial = backoff_initial
        self._backoff_max = backoff_max
        self._reconcile_interval = reconcile_interval
        self._clock = clock
        self._sleep = sleep

    # -- reads (never call the agent) -------------------------------------

    def projects(self) -> list[dict[str, object]]:
        """Return the visible projects sorted by name."""
        return [
            deepcopy(self._projects[name]) for name in sorted(self._projects) if self._visible(name)
        ]

    def get_project(self, name: str) -> dict[str, object] | None:
        """Return one visible project, or ``None``."""
        if not self._visible(name):
            return None
        project = self._projects.get(name)
        return deepcopy(project) if project is not None else None

    def host_metrics(self, seconds: float = _DEFAULT_RETENTION_SECONDS) -> list[dict[str, object]]:
        """Return host samples whose age is within ``seconds``."""
        self._prune(self._host_samples)
        now = self._clock()
        return [
            deepcopy(metrics)
            for timestamp, metrics in self._host_samples
            if now - timestamp <= seconds
        ]

    def project_metrics(
        self,
        name: str,
        seconds: float = _DEFAULT_RETENTION_SECONDS,
    ) -> list[dict[str, object]]:
        """Return one project's samples whose age is within ``seconds``."""
        if not self._visible(name):
            return []
        samples = self._project_samples.get(name)
        if samples is None:
            return []
        self._prune(samples)
        now = self._clock()
        return [deepcopy(metrics) for timestamp, metrics in samples if now - timestamp <= seconds]

    @property
    def agent_connected(self) -> bool:
        """Whether the last load or stream attempt succeeded."""
        return self._connected

    def set_excluded_projects(self, names: Iterable[str]) -> None:
        """Replace the exclusion filter used by future reads and events."""
        self._excluded = set(names)

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        """Start the background loop without blocking.

        The method is ``async`` for symmetry with :meth:`stop`, but it only
        schedules :meth:`run` and returns immediately.
        """
        if self._task is not None and not self._task.done():
            return
        if self._reconcile_task is not None and not self._reconcile_task.done():
            return
        self._stop_event.clear()
        self._connected_event.clear()
        self._task = asyncio.create_task(self.run(), name="hub-web-state")
        self._reconcile_task = asyncio.create_task(self._reconcile_loop(), name="hub-web-reconcile")

    async def stop(self) -> None:
        """Cancel the background loops and wait for them to finish."""
        self._stop_event.set()
        self._connected_event.clear()
        main_task = self._task
        reconcile_task = self._reconcile_task
        self._task = None
        self._reconcile_task = None
        if main_task is not None:
            main_task.cancel()
        if reconcile_task is not None:
            reconcile_task.cancel()
        for task in (main_task, reconcile_task):
            if task is None:
                continue
            with suppress(asyncio.CancelledError):
                await task
        self._connected = False

    async def run(self) -> None:
        """Load the project list, follow events and reconnect forever."""
        backoff = self._backoff_initial
        while not self._stop_event.is_set():
            try:
                await self._load_projects()
                self._connected = True
                self._connected_event.set()
                backoff = self._backoff_initial
                async for event in self._client.stream_events():
                    if self._stop_event.is_set():
                        break
                    await self._handle_event(event)
                    backoff = self._backoff_initial
                if self._stop_event.is_set():
                    break
                raise AgentUnavailable("agent event stream ended")
            except asyncio.CancelledError:
                raise
            except (AgentUnavailable, AgentError, AgentProtocolError) as exc:
                self._connected = False
                self._connected_event.clear()
                logger.warning("agent connection lost: %s", exc)
            except Exception:
                self._connected = False
                self._connected_event.clear()
                logger.exception("unexpected error in the agent loop")
            if self._stop_event.is_set():
                break
            try:
                await self._sleep(backoff)
            except asyncio.CancelledError:
                raise
            backoff = min(backoff * 2, self._backoff_max)
        self._connected = False
        self._connected_event.clear()

    async def _reconcile_loop(self) -> None:
        """Periodically re-list projects to heal events lost around startup."""
        first = True
        while not self._stop_event.is_set():
            await self._connected_event.wait()
            while not self._stop_event.is_set() and self._connected_event.is_set():
                delay = self._reconcile_interval
                if first and not self._projects:
                    delay = min(_FIRST_RECONCILE_INTERVAL, self._reconcile_interval)
                first = False
                await self._sleep(delay)
                if self._stop_event.is_set() or not self._connected_event.is_set():
                    break
                try:
                    await self._load_projects()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("project reconciliation failed: %s", exc)

    # -- agent input -------------------------------------------------------

    async def _load_projects(self) -> None:
        """Rebuild the project cache from ``GET /v1/projects``.

        The HTTP call happens outside the state lock. Events that land while
        the list request is in flight are newer than the snapshot, so the
        rebuilt dict is merged with them instead of replacing the cache
        wholesale.
        """
        async with self._load_lock:
            async with self._state_lock:
                revision = self._mutation_revision
            projects = await self._client.list_projects()
            rebuilt: dict[str, dict[str, object]] = {}
            self_name: str | None = None
            for item in projects:
                name = item.get("name")
                if not isinstance(name, str) or not name:
                    raise AgentProtocolError("project without a name")
                rebuilt[name] = deepcopy(item)
                if item.get("self") is True:
                    self_name = name
            async with self._state_lock:
                for name, mutated_at in self._event_mutations.items():
                    if mutated_at <= revision:
                        continue
                    current = self._projects.get(name)
                    if current is None:
                        rebuilt.pop(name, None)
                    else:
                        merged = deepcopy(rebuilt.get(name, {}))
                        merged.update(deepcopy(current))
                        rebuilt[name] = merged
                if self._self_name_revision > revision:
                    self_name = self._self_name
                self._projects = rebuilt
                self._self_name = self_name
                self._event_mutations.clear()
                for name in list(self._project_samples):
                    if name not in rebuilt:
                        del self._project_samples[name]

    async def _handle_event(self, event: dict[str, object]) -> None:
        """Update the cache from one agent event, then publish if visible."""
        event_type = event.get("type")
        if not isinstance(event_type, str):
            logger.debug("ignoring agent event without a type")
            return

        if event_type in ("project.added", "project.updated"):
            project = _object_dict(event.get("project"))
            if project is None:
                logger.debug("ignoring %s event without a project", event_type)
                return
            name = project.get("name")
            if not isinstance(name, str) or not name:
                logger.debug("ignoring %s event without a project name", event_type)
                return
            async with self._state_lock:
                self._projects[name] = deepcopy(project)
                self._mutation_revision += 1
                self._event_mutations[name] = self._mutation_revision
                if project.get("self") is True:
                    self._self_name = name
                    self._self_name_revision = self._mutation_revision
                visible = self._visible(name)
            if visible:
                self._publish(event)
            return

        if event_type == "project.removed":
            name = event.get("name")
            if not isinstance(name, str) or not name:
                logger.debug("ignoring project.removed without a name")
                return
            async with self._state_lock:
                visible = self._visible(name)
                self._projects.pop(name, None)
                self._project_samples.pop(name, None)
                self._mutation_revision += 1
                self._event_mutations[name] = self._mutation_revision
                if self._self_name == name:
                    self._self_name = None
                    self._self_name_revision = self._mutation_revision
            if visible:
                self._publish(event)
            return

        if event_type == "metrics.host":
            metrics = _object_dict(event.get("metrics"))
            if metrics is None:
                logger.debug("ignoring metrics.host without metrics")
                return
            async with self._state_lock:
                self._append_host(metrics)
            self._publish(event)
            return

        if event_type == "metrics.projects":
            projects = _object_dict(event.get("projects"))
            if projects is None:
                logger.debug("ignoring metrics.projects without projects")
                return
            async with self._state_lock:
                published = self._apply_project_metrics(projects)
            if published is not None:
                self._publish(published)
            return

        if event_type == "heartbeat":
            self._publish(event)
            return

        if event_type in ("notification", "job.updated"):
            self._publish(event)
            return

        logger.debug("ignoring unknown agent event type %s", event_type)

    def _apply_project_metrics(self, projects: dict[str, object]) -> dict[str, object] | None:
        """Store project samples and return the visible subset to publish."""
        now = self._clock()
        visible: dict[str, object] = {}
        mutated: list[str] = []
        for name, raw_metrics in projects.items():
            metrics = _object_dict(raw_metrics)
            if metrics is None:
                continue
            current = self._projects.get(name)
            if current is not None:
                changed = False
                if "cpu_percent" in metrics:
                    current["cpu_percent"] = metrics["cpu_percent"]
                    changed = True
                if "memory_mb" in metrics:
                    current["memory_mb"] = metrics["memory_mb"]
                    changed = True
                if changed:
                    mutated.append(name)
            samples = self._project_samples.setdefault(name, deque())
            samples.append((now, deepcopy(metrics)))
            self._prune(samples)
            if self._visible(name):
                visible[name] = deepcopy(metrics)
        if mutated:
            self._mutation_revision += 1
            for name in mutated:
                self._event_mutations[name] = self._mutation_revision
        if visible:
            return {"type": "metrics.projects", "projects": visible}
        return None

    def _append_host(self, metrics: dict[str, object]) -> None:
        """Append one host sample to the retention ring."""
        self._host_samples.append((self._clock(), deepcopy(metrics)))
        self._prune(self._host_samples)

    def _prune(self, samples: deque[tuple[float, dict[str, object]]]) -> None:
        """Drop samples older than the retention window."""
        threshold = self._clock() - self._retention_seconds
        while samples and samples[0][0] < threshold:
            samples.popleft()

    # -- filtering ---------------------------------------------------------

    def _visible(self, name: str) -> bool:
        """Whether a project may be exposed to clients.

        Only projects present in the cache are visible: a metrics frame that
        arrives before the agent announced the project is dropped instead of
        leaking the web container itself during startup.
        """
        return name in self._projects and name != self._self_name and name not in self._excluded

    # -- SSE publication ---------------------------------------------------

    def _publish(self, event: dict[str, object]) -> None:
        """Assign an id and fan one event out to every subscriber."""
        self._event_id += 1
        item: SseEvent = (self._event_id, deepcopy(event))
        self._history.append(item)
        for queue in self._subscribers:
            self._push(queue, item)

    def publish_internal(self, event: dict[str, object]) -> None:
        """Publish a web-originated event (jobs, notifications)."""
        self._publish(event)

    @staticmethod
    def _push(queue: asyncio.Queue[SseEvent], item: SseEvent) -> None:
        """Never block a producer: drop the oldest item when full."""
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            with suppress(asyncio.QueueEmpty):
                queue.get_nowait()
            queue.put_nowait(item)

    async def subscribe(self, last_event_id: int | None = None) -> AsyncGenerator[SseEvent, None]:
        """Replay history after ``last_event_id`` then yield live events.

        The subscriber is removed from the fan-out in ``finally`` when the
        consumer closes the iterator or the task is cancelled.
        """
        queue: asyncio.Queue[SseEvent] = asyncio.Queue(maxsize=_SUBSCRIBER_QUEUE_SIZE)
        self._subscribers.add(queue)
        try:
            if last_event_id is not None:
                for event_id, event in list(self._history):
                    if event_id > last_event_id:
                        yield event_id, deepcopy(event)
            while True:
                yield await queue.get()
        finally:
            self._subscribers.discard(queue)
