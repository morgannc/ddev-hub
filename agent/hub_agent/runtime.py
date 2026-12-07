"""Background runtime driving the agent caches (SPECS §5.2, §5.4).

:class:`AgentRuntime` owns every periodic loop that feeds :class:`AgentState`:

* a non-blocking initial registry refresh publishing the skeleton before any
  enrichment, then a static-config pass and a describe warm pass;
* host metrics every 2 s and per-project metrics every 5 s;
* ``ddev describe`` enrichment every 60 s (the service keeps a 600 s TTL);
* folder sizes every 60 s (the service keeps a 1800 s TTL, so a real walk
  happens every 30 min);
* a heartbeat every 15 s.

The registry watcher and the Docker event watcher are started with the loops
and stopped with them. Every loop isolates its own exceptions so a transient
Docker, psutil or filesystem failure never kills the runtime. Nothing here
starts, stops or restarts a project: the watchers only invalidate the cache.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextlib import suppress
from typing import Protocol

from hub_agent.config import AgentSettings
from hub_agent.docker_events import DockerEventWatcher, DockerSdkEventSource
from hub_agent.models import HostMetrics, ProjectMetrics, ProjectState
from hub_agent.registry import ChangeCallback, RegistryEntry
from hub_agent.sizes import SizeInfo
from hub_agent.state import MetricsSource, SizeSource, StateView

logger = logging.getLogger("hub_agent.runtime")


class ManagedRegistry(Protocol):
    """Registry cache with the lifecycle methods used by the runtime."""

    on_change: ChangeCallback | None

    def snapshot(self) -> Mapping[str, RegistryEntry]: ...

    async def refresh(self) -> Mapping[str, RegistryEntry]: ...

    def start(self) -> None: ...

    def stop(self) -> None: ...

    async def wait_closed(self) -> None: ...


class RuntimeWatcher(Protocol):
    """Background watcher started and stopped with the runtime."""

    def start(self) -> None: ...

    def stop(self) -> None: ...

    async def wait_closed(self) -> None: ...


class RuntimeState(StateView, Protocol):
    """Mutating side of :class:`AgentState` used by the loops."""

    async def refresh(
        self,
        *,
        force_describe: bool = False,
        include_metrics: bool = True,
        include_enrichment: bool = True,
        include_describe: bool = True,
        refresh_files: bool = False,
        names: Collection[str] | None = None,
    ) -> list[ProjectState]: ...

    async def on_registry_change(self, snapshot: Mapping[str, RegistryEntry]) -> None: ...

    async def on_docker_event(self, event: object) -> None: ...

    def apply_host_metrics(self, metrics: HostMetrics) -> None: ...

    def apply_project_metrics(self, metrics: Mapping[str, ProjectMetrics]) -> None: ...

    def apply_sizes(self, sizes: Mapping[str, SizeInfo]) -> None: ...

    def publish_heartbeat(self) -> None: ...


class AgentRuntime:
    """Start, supervise and stop the agent background loops."""

    def __init__(
        self,
        settings: AgentSettings,
        state: RuntimeState,
        registry: ManagedRegistry,
        metrics: MetricsSource,
        sizes: SizeSource,
        docker_watcher: RuntimeWatcher | None = None,
        host_interval: float = 2.0,
        projects_interval: float = 5.0,
        describe_interval: float = 60.0,
        sizes_interval: float = 60.0,
        heartbeat_interval: float = 15.0,
        startup_projects_delay: float = 0.0,
        startup_describe_delay: float = 0.0,
        startup_sizes_delay: float = 0.0,
    ) -> None:
        self._settings = settings
        self._state = state
        self._registry = registry
        self._metrics = metrics
        self._sizes = sizes
        self._docker_watcher: RuntimeWatcher = (
            DockerEventWatcher(DockerSdkEventSource(), state.on_docker_event)
            if docker_watcher is None
            else docker_watcher
        )
        self._host_interval = host_interval
        self._projects_interval = projects_interval
        self._describe_interval = describe_interval
        self._sizes_interval = sizes_interval
        self._heartbeat_interval = heartbeat_interval
        self._startup_projects_delay = startup_projects_delay
        self._startup_describe_delay = startup_describe_delay
        self._startup_sizes_delay = startup_sizes_delay

        self._stop_event = asyncio.Event()
        self._stop_lock = asyncio.Lock()
        self._ready = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []
        self._started = False

    @property
    def state(self) -> RuntimeState:
        """The single state instance shared with the HTTP routes."""
        return self._state

    @property
    def registry(self) -> ManagedRegistry:
        """The registry watched by this runtime."""
        return self._registry

    async def start(self) -> None:
        """Wire the callbacks, start the watchers and spawn the loops.

        Returns immediately: the initial registry refresh runs as a background
        task, so uvicorn is not blocked by a slow Docker daemon or ``ddev``.
        """
        if self._started:
            return
        self._started = True
        self._stop_event = asyncio.Event()
        self._ready = asyncio.Event()

        self._registry.on_change = self._state.on_registry_change
        self._registry.start()
        self._docker_watcher.start()

        self._tasks = [
            asyncio.create_task(self._initial_refresh(), name="hub-runtime-init"),
            asyncio.create_task(
                self._loop(self._host_interval, self._tick_host, "host"),
                name="hub-runtime-host",
            ),
            asyncio.create_task(
                self._loop(
                    self._projects_interval,
                    self._tick_projects,
                    "projects",
                    initial_delay=self._startup_projects_delay,
                ),
                name="hub-runtime-projects",
            ),
            asyncio.create_task(
                self._loop(
                    self._describe_interval,
                    self._tick_describe,
                    "describe",
                    initial_delay=self._startup_describe_delay,
                ),
                name="hub-runtime-describe",
            ),
            asyncio.create_task(
                self._loop(
                    self._sizes_interval,
                    self._tick_sizes,
                    "sizes",
                    initial_delay=self._startup_sizes_delay,
                ),
                name="hub-runtime-sizes",
            ),
            asyncio.create_task(
                self._loop(self._heartbeat_interval, self._tick_heartbeat, "heartbeat"),
                name="hub-runtime-heartbeat",
            ),
        ]

    async def stop(self) -> None:
        """Cancel every loop and close both watchers; safe to call twice."""
        async with self._stop_lock:
            if not self._started:
                return
            self._started = False
            self._stop_event.set()

            tasks = self._tasks
            self._tasks = []
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

            await self._stop_registry()
            await self._stop_watcher()

    async def _stop_registry(self) -> None:
        try:
            self._registry.stop()
        except Exception as exc:
            logger.warning("registry stop failed (%s)", type(exc).__name__)
        try:
            await self._registry.wait_closed()
        except Exception as exc:
            logger.warning("registry wait_closed failed (%s)", type(exc).__name__)

    async def _stop_watcher(self) -> None:
        try:
            self._docker_watcher.stop()
        except Exception as exc:
            logger.warning("docker watcher stop failed (%s)", type(exc).__name__)
        try:
            await self._docker_watcher.wait_closed()
        except Exception as exc:
            logger.warning("docker watcher wait_closed failed (%s)", type(exc).__name__)

    async def _initial_refresh(self) -> None:
        """Publish the skeleton, then warm static config and describe caches.

        The skeleton pass runs before enrichment and sets ``_ready`` in a
        ``finally`` so the background loops never wait on a slow or broken
        ``ddev describe``. Each later pass isolates its own failure.
        """
        try:
            await self._registry.refresh()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("initial registry refresh failed (%s)", type(exc).__name__)

        try:
            await self._state.refresh(include_metrics=False, include_enrichment=False)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("initial skeleton refresh failed (%s)", type(exc).__name__)
        finally:
            self._ready.set()

        try:
            await self._state.refresh(
                include_metrics=False,
                include_enrichment=True,
                include_describe=False,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("initial static refresh failed (%s)", type(exc).__name__)

        try:
            await self._state.refresh(
                include_metrics=False,
                include_enrichment=True,
                include_describe=True,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("initial describe refresh failed (%s)", type(exc).__name__)

    async def _loop(
        self,
        interval: float,
        step: Callable[[], Awaitable[None]],
        label: str,
        initial_delay: float = 0.0,
    ) -> None:
        """Run ``step`` every ``interval`` seconds, after ``_ready`` and a delay."""
        await self._ready.wait()
        if initial_delay > 0 and await self._sleep_or_stop(initial_delay):
            return
        while not self._stop_event.is_set():
            try:
                await step()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("%s loop iteration failed (%s)", label, type(exc).__name__)
            if await self._sleep_or_stop(interval):
                return

    async def _tick_host(self) -> None:
        metrics = await self._metrics.host()
        self._state.apply_host_metrics(metrics)

    async def _tick_projects(self) -> None:
        metrics = await self._metrics.projects(self._registry.snapshot())
        self._state.apply_project_metrics(metrics)

    async def _tick_describe(self) -> None:
        # Docker stats live on the dedicated metrics loop; the describe pass
        # only recomputes status and enrichment.
        await self._state.refresh(include_metrics=False)

    async def _tick_sizes(self) -> None:
        sizes = await self._sizes.refresh(
            self._registry.snapshot(),
            limit=self._settings.sizes_per_tick,
        )
        self._state.apply_sizes(sizes)

    async def _tick_heartbeat(self) -> None:
        self._state.publish_heartbeat()

    async def _sleep_or_stop(self, seconds: float) -> bool:
        with suppress(TimeoutError):
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)
        return self._stop_event.is_set()
