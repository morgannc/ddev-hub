"""Aggregated agent state and change detection (SPECS §5.2).

:class:`AgentState` is the single in-memory source of truth behind the HTTP
routes. Each :meth:`AgentState.refresh` pass merges the registry, the Docker
state, per-project metrics, ``ddev describe`` enrichment and the cached folder
sizes into :class:`ProjectState` models, then diffs the result against the
previous cache to publish ``project.added|updated|removed`` events.

Only injected services are touched: importing or constructing this module never
opens a Docker connection, runs ``ddev`` or reads the host registry. Background
loops and HTTP routes are wired at runtime.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol, cast

from hub_agent.config import AgentSettings
from hub_agent.docker_state import DockerState
from hub_agent.enrich import EnrichmentService
from hub_agent.events import EventBus
from hub_agent.metrics import MetricsService
from hub_agent.models import HostMetrics, ProjectMetrics, ProjectState, ProjectStatus
from hub_agent.registry import ProjectRegistry, RegistryEntry
from hub_agent.sizes import SizeInfo, SizeService, apply_size

logger = logging.getLogger("hub_agent.state")

if TYPE_CHECKING:
    from hub_agent.runtime import AgentRuntime, ManagedRegistry


class RegistrySource(Protocol):
    """Read-only registry cache used by :class:`AgentState`."""

    def snapshot(self) -> Mapping[str, RegistryEntry]: ...

    async def refresh(self) -> Mapping[str, RegistryEntry]: ...


class DockerStateSource(Protocol):
    """Docker correlation service producing one state per registry entry."""

    async def collect(
        self,
        registry: Mapping[str, RegistryEntry],
        overrides: Mapping[str, ProjectStatus] | None = None,
    ) -> Mapping[str, ProjectState]: ...


class MetricsSource(Protocol):
    """Per-project container and host metrics aggregation."""

    async def host(self) -> HostMetrics: ...

    async def projects(
        self,
        registry: Mapping[str, RegistryEntry],
    ) -> Mapping[str, ProjectMetrics]: ...


class EnrichmentSource(Protocol):
    """``ddev describe`` / config / CMS / git enrichment."""

    async def enrich(
        self,
        entry: RegistryEntry,
        state: ProjectState,
        *,
        force: bool = False,
    ) -> ProjectState: ...


class SizeSource(Protocol):
    """Folder size service consumed by the background loop."""

    def should_refresh(self, name: str) -> bool: ...

    async def refresh(
        self,
        registry: Mapping[str, RegistryEntry],
        *,
        force: bool = False,
    ) -> Mapping[str, SizeInfo]: ...


class StateView(Protocol):
    """Read side of :class:`AgentState` used by the HTTP routes."""

    @property
    def event_bus(self) -> EventBus: ...

    def snapshot(self) -> list[ProjectState]: ...

    def registry_snapshot(self) -> Mapping[str, RegistryEntry]: ...

    def get(self, name: str) -> ProjectState | None: ...

    async def rescan(self) -> list[ProjectState]: ...


def _comparable(state: ProjectState) -> dict[str, object]:
    """Return the JSON form used by the diff; ``last_seen`` is volatile."""
    return state.model_dump(mode="json", exclude={"last_seen"})


class AgentState:
    """Merge every data source into a cached, diffable project snapshot."""

    def __init__(
        self,
        settings: AgentSettings,
        registry: RegistrySource,
        docker_state: DockerStateSource,
        metrics: MetricsSource,
        enrichment: EnrichmentSource,
        sizes: SizeSource,
        event_bus: EventBus | None = None,
    ) -> None:
        self._settings = settings
        self._registry = registry
        self._docker_state = docker_state
        self._metrics = metrics
        self._enrichment = enrichment
        self._sizes_service: SizeSource = sizes
        self._bus = EventBus() if event_bus is None else event_bus

        self._states: dict[str, ProjectState] = {}
        self._overrides: dict[str, ProjectStatus] = {}
        self._host_metrics: HostMetrics | None = None
        self._project_metrics: dict[str, ProjectMetrics] = {}
        self._sizes: dict[str, SizeInfo] = {}
        self._lock = asyncio.Lock()

    @property
    def event_bus(self) -> EventBus:
        """Bus shared with the ``/v1/events`` route."""
        return self._bus

    @property
    def settings(self) -> AgentSettings:
        """Settings this state was built with (read-only)."""
        return self._settings

    @property
    def registry(self) -> RegistrySource:
        """Registry cache feeding this state (read-only)."""
        return self._registry

    @property
    def metrics(self) -> MetricsSource:
        """Metrics service feeding this state (read-only)."""
        return self._metrics

    @property
    def sizes(self) -> SizeSource:
        """Folder size service feeding this state (read-only)."""
        return self._sizes_service

    def snapshot(self) -> list[ProjectState]:
        """Return the cached states sorted by project name."""
        return self._sorted_states()

    def registry_snapshot(self) -> Mapping[str, RegistryEntry]:
        """Return a copy of the current registry for target validation.

        The action and logs routes resolve the target approot from this copy;
        a failed registry read is treated as an empty registry so the route
        answers 404 instead of leaking an internal error.
        """
        try:
            return dict(self._registry.snapshot())
        except Exception as exc:
            logger.warning("registry snapshot failed (%s)", type(exc).__name__)
            return {}

    def get(self, name: str) -> ProjectState | None:
        """Return one cached project state, or ``None`` when unknown."""
        state = self._states.get(name)
        return None if state is None else state.model_copy()

    async def refresh(
        self,
        *,
        force_describe: bool = False,
        include_metrics: bool = True,
        include_enrichment: bool = True,
    ) -> list[ProjectState]:
        """Rebuild the aggregated state and publish the resulting diff.

        Every downstream failure is isolated: a broken Docker listing keeps the
        previous cache, a failed metrics probe yields no metrics and an
        enrichment error leaves the base state untouched.

        ``include_metrics`` and ``include_enrichment`` let a latency-sensitive
        caller (the admin rescan) recompute status from Docker without running
        Docker ``stats`` on every container or a ``ddev describe`` pass; the
        background loops keep both caches warm.
        """
        async with self._lock:
            try:
                registry = dict(self._registry.snapshot())
            except Exception as exc:
                logger.warning("registry snapshot failed (%s)", type(exc).__name__)
                return self._sorted_states()

            try:
                collected = await self._docker_state.collect(registry, dict(self._overrides))
            except Exception as exc:
                logger.warning("docker state collection failed (%s)", type(exc).__name__)
                return self._sorted_states()

            if include_metrics:
                project_metrics = await self._collect_project_metrics(registry)
                self._project_metrics = dict(project_metrics)
            else:
                project_metrics = dict(self._project_metrics)

            new_states: dict[str, ProjectState] = {}
            for name, entry in registry.items():
                state = collected.get(name)
                if state is None:
                    continue
                metrics = project_metrics.get(name)
                if metrics is not None:
                    state = state.model_copy(
                        update={
                            "cpu_percent": metrics.cpu_percent,
                            "memory_mb": metrics.memory_mb,
                        }
                    )

                if include_enrichment:
                    previous = self._states.get(name)
                    force = force_describe or previous is None or previous.status != state.status
                    try:
                        state = await self._enrichment.enrich(entry, state, force=force)
                    except Exception as exc:
                        logger.warning("enrichment failed for %s (%s)", name, type(exc).__name__)

                size = self._sizes.get(name)
                if size is not None:
                    state = apply_size(state, size)
                new_states[name] = state

            self._publish_diff(self._states, new_states)
            self._states = new_states
            return self._sorted_states()

    async def rescan(self) -> list[ProjectState]:
        """Reload the registry and recompute status with a lightweight pass.

        Only the registry and Docker container state are refreshed: Docker
        ``stats`` and ``ddev describe`` stay on the background loops so the
        admin request answers quickly even on a host with many projects.
        Newly discovered projects are announced and enriched by the next
        background tick.
        """
        try:
            await self._registry.refresh()
        except Exception as exc:
            logger.warning("registry rescan failed (%s)", type(exc).__name__)
        return await self.refresh(include_metrics=False, include_enrichment=False)

    async def on_registry_change(self, snapshot: Mapping[str, RegistryEntry]) -> None:
        """Registry watcher callback; the snapshot is already loaded."""
        _ = snapshot
        # Docker stats are collected by the dedicated metrics loop; skipping
        # them here keeps the event-driven refresh fast.
        await self.refresh(include_metrics=False)

    async def on_docker_event(self, event: object) -> None:
        """Docker event callback: refresh so the next pass recomputes status.

        No action is triggered: the status change detected by the refresh pass
        forces ``ddev describe`` for that project. Metrics stay on the dedicated
        loop so a burst of container events never serialises Docker ``stats``
        calls behind the refresh lock.
        """
        _ = event
        await self.refresh(include_metrics=False)

    def set_override(self, name: str, status: ProjectStatus) -> None:
        """Record an in-flight ``starting``/``stopping`` status.

        The override is applied to the cached state immediately but no event is
        published: the action runner calls :meth:`refresh` once the Docker state
        settles, which emits ``project.updated``.
        """
        self._overrides[name] = status
        current = self._states.get(name)
        if current is not None and current.status != status:
            self._states[name] = current.model_copy(update={"status": status})

    def clear_override(self, name: str) -> None:
        """Forget an override; the next :meth:`refresh` recomputes the status."""
        self._overrides.pop(name, None)

    def mark_action(self, name: str, status: ProjectStatus) -> None:
        """Mark an in-flight ``starting``/``stopping`` action and publish it.

        The override feeds the next Docker collection and the cached state is
        updated immediately, so a ``project.updated`` event is emitted without
        waiting for a full refresh. The runner calls :meth:`clear_action` and
        :meth:`refresh` once the process exits.
        """
        self.set_override(name, status)
        current = self._states.get(name)
        if current is None:
            return
        updated = current.model_copy(update={"status": status})
        self._states[name] = updated
        self._bus.publish({"type": "project.updated", "project": updated.model_dump(mode="json")})

    def clear_action(self, name: str) -> None:
        """Drop an action override; the next :meth:`refresh` recomputes status."""
        self.clear_override(name)

    def apply_host_metrics(self, metrics: HostMetrics) -> None:
        """Store and publish a ``metrics.host`` event."""
        self._host_metrics = metrics
        self._bus.publish({"type": "metrics.host", "metrics": metrics.model_dump(mode="json")})

    def apply_project_metrics(self, metrics: Mapping[str, ProjectMetrics]) -> None:
        """Merge CPU/RAM into the cache and publish ``metrics.projects``.

        Only the metrics event is emitted: a metrics-only change must not
        produce ``project.updated``.
        """
        payload: dict[str, object] = {}
        for name, item in metrics.items():
            self._project_metrics[name] = item
            payload[name] = item.model_dump(mode="json")
            current = self._states.get(name)
            if current is not None:
                self._states[name] = current.model_copy(
                    update={
                        "cpu_percent": item.cpu_percent,
                        "memory_mb": item.memory_mb,
                    }
                )
        self._bus.publish({"type": "metrics.projects", "projects": payload})

    def apply_sizes(self, sizes: Mapping[str, SizeInfo]) -> None:
        """Cache folder sizes and publish ``project.updated`` when they change."""
        for name, info in sizes.items():
            self._sizes[name] = info
            current = self._states.get(name)
            if current is None:
                continue
            if current.disk_bytes == info.bytes and current.disk_label == info.label:
                continue
            updated = apply_size(current, info)
            self._states[name] = updated
            self._bus.publish(
                {"type": "project.updated", "project": updated.model_dump(mode="json")}
            )

    def publish_heartbeat(self) -> None:
        """Publish a ``heartbeat`` event with an ISO UTC timestamp."""
        timestamp = datetime.now(UTC).isoformat()
        self._bus.publish({"type": "heartbeat", "timestamp": timestamp})

    def _sorted_states(self) -> list[ProjectState]:
        return [self._states[name].model_copy() for name in sorted(self._states)]

    async def _collect_project_metrics(
        self,
        registry: Mapping[str, RegistryEntry],
    ) -> Mapping[str, ProjectMetrics]:
        try:
            return await self._metrics.projects(registry)
        except Exception as exc:
            logger.warning("project metrics failed (%s)", type(exc).__name__)
            return {}

    def _publish_diff(
        self,
        previous: Mapping[str, ProjectState],
        current: Mapping[str, ProjectState],
    ) -> None:
        previous_names = set(previous)
        current_names = set(current)

        for name in sorted(current_names - previous_names):
            self._bus.publish(
                {
                    "type": "project.added",
                    "project": current[name].model_dump(mode="json"),
                }
            )
        for name in sorted(previous_names & current_names):
            if _comparable(previous[name]) != _comparable(current[name]):
                self._bus.publish(
                    {
                        "type": "project.updated",
                        "project": current[name].model_dump(mode="json"),
                    }
                )
        for name in sorted(previous_names - current_names):
            self._bus.publish({"type": "project.removed", "name": name})


def build_default_state(settings: AgentSettings) -> AgentState:
    """Wire the production services; construction performs no I/O."""
    return AgentState(
        settings,
        ProjectRegistry(settings),
        DockerState(settings),
        MetricsService(settings),
        EnrichmentService(settings),
        SizeService(settings),
        EventBus(),
    )


def build_default_runtime(settings: AgentSettings) -> AgentRuntime:
    """Build the production runtime around a single :class:`AgentState`.

    The registry, metrics, sizes and event bus are the exact instances held by
    the state, so the background loops, the routes and the event stream all
    share one cache. Construction performs no I/O; ``await runtime.start()``
    begins the loops.
    """
    from hub_agent.runtime import AgentRuntime

    state = build_default_state(settings)
    return AgentRuntime(
        settings,
        state,
        cast("ManagedRegistry", state.registry),
        state.metrics,
        state.sizes,
    )
