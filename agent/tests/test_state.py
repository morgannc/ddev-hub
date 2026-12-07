"""Unit tests for the aggregated agent state.

Every data source is a fake: no test loads the Docker SDK, calls ddev or reads
the host registry. The event bus is real so event ordering and payloads are
exercised end to end without the HTTP layer.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from hub_agent.config import AgentSettings
from hub_agent.events import Event, EventBus
from hub_agent.models import HostMetrics, ProjectMetrics, ProjectState, ProjectStatus
from hub_agent.registry import RegistryEntry
from hub_agent.sizes import SizeInfo
from hub_agent.state import AgentState

Action = Callable[[], Awaitable[None]]

_ACTIVE_OVERRIDES: frozenset[str] = frozenset({"starting", "stopping"})


def make_entry(name: str) -> RegistryEntry:
    return RegistryEntry(
        name=name,
        approot=Path("/home") / name,
        docroot=None,
        type="php",
        outside_root=False,
        raw={},
    )


class FakeRegistry:
    def __init__(self, entries: Mapping[str, RegistryEntry]) -> None:
        self.entries: dict[str, RegistryEntry] = dict(entries)
        self.refresh_calls = 0

    def snapshot(self) -> dict[str, RegistryEntry]:
        return dict(self.entries)

    async def refresh(self) -> dict[str, RegistryEntry]:
        self.refresh_calls += 1
        return dict(self.entries)


class FakeDockerState:
    def __init__(self, settings: AgentSettings, statuses: Mapping[str, ProjectStatus]) -> None:
        self._settings = settings
        self.statuses: dict[str, ProjectStatus] = dict(statuses)
        self.fail = False
        self.overrides_seen: list[dict[str, ProjectStatus]] = []

    async def collect(
        self,
        registry: Mapping[str, RegistryEntry],
        overrides: Mapping[str, ProjectStatus] | None = None,
    ) -> dict[str, ProjectState]:
        if self.fail:
            raise RuntimeError("docker unavailable")
        active = dict(overrides or {})
        self.overrides_seen.append(active)
        last_seen = datetime.now(UTC).isoformat()
        states: dict[str, ProjectState] = {}
        for name, entry in registry.items():
            override = active.get(name)
            if override is not None and override in _ACTIVE_OVERRIDES:
                status: ProjectStatus = override
            else:
                status = self.statuses.get(name, "stopped")
            states[name] = ProjectState(
                name=name,
                approot=str(entry.approot) if entry.approot is not None else "",
                status=status,
                self=name == self._settings.site_name,
                outside_root=entry.outside_root,
                type=entry.type or "",
                last_seen=last_seen,
            )
        return states


class FakeMetrics:
    def __init__(self, values: Mapping[str, ProjectMetrics] | None = None) -> None:
        self.values: dict[str, ProjectMetrics] = dict(values or {})
        self.calls = 0

    async def host(self) -> HostMetrics:
        return make_host_metrics()

    async def projects(
        self,
        registry: Mapping[str, RegistryEntry],
    ) -> dict[str, ProjectMetrics]:
        self.calls += 1
        return {name: value for name, value in self.values.items() if name in registry}


class FakeEnrichment:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []
        self.include_describe_calls: list[bool] = []
        self.refresh_files_calls: list[bool] = []
        self.fail = False
        self.block: asyncio.Event | None = None
        self.entered = asyncio.Event()

    async def enrich(
        self,
        entry: RegistryEntry,
        state: ProjectState,
        *,
        force: bool = False,
        include_describe: bool = True,
        refresh_files: bool = False,
    ) -> ProjectState:
        self.calls.append((entry.name, force))
        self.include_describe_calls.append(include_describe)
        self.refresh_files_calls.append(refresh_files)
        self.entered.set()
        if self.block is not None:
            await self.block.wait()
        if self.fail:
            raise RuntimeError("enrich failed")
        return state.model_copy(
            update={
                "php_version": "8.3",
                "cms": "drupal",
                "cms_version": "10.3.1",
                "urls": [f"https://{entry.name}.ddev.site"],
            }
        )


class FakeSizes:
    def should_refresh(self, name: str) -> bool:
        return True

    async def refresh(
        self,
        registry: Mapping[str, RegistryEntry],
        *,
        force: bool = False,
        limit: int | None = None,
    ) -> dict[str, SizeInfo]:
        _ = registry, force, limit
        return {}


def make_state() -> tuple[
    AgentState,
    FakeRegistry,
    FakeDockerState,
    FakeMetrics,
    FakeEnrichment,
    EventBus,
]:
    settings = AgentSettings(site_name="ddev-hub")
    registry = FakeRegistry(
        {
            "ddev-hub": make_entry("ddev-hub"),
            "alpha": make_entry("alpha"),
        }
    )
    docker = FakeDockerState(settings, {"ddev-hub": "running", "alpha": "running"})
    metrics = FakeMetrics()
    enrichment = FakeEnrichment()
    bus = EventBus()
    state = AgentState(settings, registry, docker, metrics, enrichment, FakeSizes(), bus)
    return state, registry, docker, metrics, enrichment, bus


def refresher(state: AgentState, *, force: bool = False) -> Action:
    async def run() -> None:
        await state.refresh(force_describe=force)

    return run


def make_host_metrics() -> HostMetrics:
    return HostMetrics(
        cpu_percent=12.5,
        memory_total_bytes=16_000,
        memory_used_bytes=6_000,
        memory_available_bytes=10_000,
        memory_percent=37.5,
        load_average=[0.5, 0.25, 0.1],
        disks=[],
        timestamp="2026-01-01T00:00:00+00:00",
    )


async def _next(stream: AsyncGenerator[Event, None]) -> Event:
    return await anext(stream)


def subscribe(bus: EventBus) -> tuple[AsyncGenerator[Event, None], asyncio.Task[Event]]:
    stream = cast(AsyncGenerator[Event, None], bus.subscribe())
    return stream, asyncio.create_task(_next(stream))


async def capture(bus: EventBus, expected: int, action: Action) -> list[Event]:
    stream, pending = subscribe(bus)
    await asyncio.sleep(0)
    await action()
    events: list[Event] = [await asyncio.wait_for(pending, 1.0)]
    for _ in range(expected - 1):
        events.append(await asyncio.wait_for(anext(stream), 1.0))
    await stream.aclose()
    return events


async def assert_no_events(bus: EventBus, action: Action) -> None:
    stream, pending = subscribe(bus)
    await asyncio.sleep(0)
    await action()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(pending, 0.05)
    await stream.aclose()


def project_payloads(events: list[Event]) -> dict[str, dict[str, object]]:
    payloads: dict[str, dict[str, object]] = {}
    for event in events:
        raw = event.get("project")
        assert isinstance(raw, dict)
        project = cast(dict[str, object], raw)
        name = project.get("name")
        assert isinstance(name, str)
        payloads[name] = project
    return payloads


async def test_first_refresh_publishes_added_events_with_full_payloads() -> None:
    state, _registry, _docker, _metrics, _enrichment, bus = make_state()

    events = await capture(bus, 2, refresher(state))

    assert [event["type"] for event in events] == ["project.added", "project.added"]
    projects = project_payloads(events)
    assert set(projects) == {"alpha", "ddev-hub"}
    assert projects["ddev-hub"]["self"] is True
    assert projects["alpha"]["self"] is False
    assert projects["alpha"]["status"] == "running"
    assert set(projects["alpha"]) == set(ProjectState.model_fields)
    assert [item.name for item in state.snapshot()] == ["alpha", "ddev-hub"]


async def test_second_refresh_without_change_publishes_nothing() -> None:
    state, _registry, _docker, _metrics, _enrichment, bus = make_state()
    await state.refresh()

    await assert_no_events(bus, refresher(state))


async def test_status_change_forces_describe_and_publishes_updated() -> None:
    state, _registry, docker, _metrics, enrichment, bus = make_state()
    await state.refresh()
    enrichment.calls.clear()
    docker.statuses["alpha"] = "stopped"

    events = await capture(bus, 1, refresher(state))

    assert events[0]["type"] == "project.updated"
    project = cast(dict[str, object], events[0]["project"])
    assert project["name"] == "alpha"
    assert project["status"] == "stopped"
    assert dict(enrichment.calls) == {"ddev-hub": False, "alpha": True}


async def test_removed_project_publishes_removed_event() -> None:
    state, registry, _docker, _metrics, _enrichment, bus = make_state()
    await state.refresh()
    registry.entries.pop("alpha")

    events = await capture(bus, 1, refresher(state))

    assert events == [{"type": "project.removed", "name": "alpha"}]
    assert [item.name for item in state.snapshot()] == ["ddev-hub"]


async def test_apply_host_metrics_publishes_event() -> None:
    state, _registry, _docker, _metrics, _enrichment, bus = make_state()
    await state.refresh()
    host = make_host_metrics()

    async def action() -> None:
        state.apply_host_metrics(host)

    events = await capture(bus, 1, action)

    assert events[0]["type"] == "metrics.host"
    payload = cast(dict[str, object], events[0]["metrics"])
    assert payload["cpu_percent"] == pytest.approx(12.5)
    assert payload["timestamp"] == "2026-01-01T00:00:00+00:00"


async def test_apply_project_metrics_updates_cache_without_project_updated() -> None:
    state, _registry, _docker, _metrics, _enrichment, bus = make_state()
    await state.refresh()
    values = {
        "alpha": ProjectMetrics(cpu_percent=12.5, memory_mb=64.0, container_count=2),
    }

    async def action() -> None:
        state.apply_project_metrics(values)

    events = await capture(bus, 1, action)

    assert [event["type"] for event in events] == ["metrics.projects"]
    projects = cast(dict[str, dict[str, object]], events[0]["projects"])
    assert projects["alpha"]["memory_mb"] == pytest.approx(64.0)
    alpha = state.get("alpha")
    assert alpha is not None
    assert alpha.cpu_percent == pytest.approx(12.5)
    assert alpha.memory_mb == pytest.approx(64.0)


async def test_apply_sizes_publishes_only_on_change() -> None:
    state, _registry, _docker, _metrics, _enrichment, bus = make_state()
    await state.refresh()
    info = SizeInfo(name="alpha", bytes=2048, label="2.0 KB", computed_at=1.0)

    async def action() -> None:
        state.apply_sizes({"alpha": info})

    events = await capture(bus, 1, action)

    assert events[0]["type"] == "project.updated"
    project = cast(dict[str, object], events[0]["project"])
    assert project["disk_bytes"] == 2048
    assert project["disk_label"] == "2.0 KB"
    alpha = state.get("alpha")
    assert alpha is not None
    assert alpha.disk_bytes == 2048

    await assert_no_events(bus, action)


async def test_rescan_reloads_registry_without_heavy_refresh() -> None:
    state, registry, _docker, metrics, enrichment, _bus = make_state()
    await state.refresh()
    enrichment.calls.clear()
    registry.refresh_calls = 0
    metrics_calls = metrics.calls

    await state.rescan()

    assert registry.refresh_calls == 1
    assert enrichment.calls == []
    assert metrics.calls == metrics_calls


async def test_override_is_propagated_to_docker_collect() -> None:
    state, _registry, docker, _metrics, _enrichment, bus = make_state()
    await state.refresh()
    state.set_override("alpha", "starting")

    async def noop() -> None:
        return None

    await assert_no_events(bus, noop)
    alpha = state.get("alpha")
    assert alpha is not None
    assert alpha.status == "starting"

    docker.overrides_seen.clear()
    await state.refresh()
    assert docker.overrides_seen[-1] == {"alpha": "starting"}

    state.clear_override("alpha")
    events = await capture(bus, 1, refresher(state))
    assert events[0]["type"] == "project.updated"
    project = cast(dict[str, object], events[0]["project"])
    assert project["status"] == "running"
    assert docker.overrides_seen[-1] == {}


async def test_mark_action_updates_cache_and_publishes_immediately() -> None:
    state, _registry, _docker, _metrics, _enrichment, bus = make_state()
    await state.refresh()

    async def action() -> None:
        state.mark_action("alpha", "starting")

    events = await capture(bus, 1, action)

    assert events[0]["type"] == "project.updated"
    project = cast(dict[str, object], events[0]["project"])
    assert project["name"] == "alpha"
    assert project["status"] == "starting"
    alpha = state.get("alpha")
    assert alpha is not None
    assert alpha.status == "starting"


async def test_clear_action_drops_override_and_refresh_recomputes() -> None:
    state, _registry, _docker, _metrics, _enrichment, bus = make_state()
    await state.refresh()
    state.mark_action("alpha", "stopping")

    async def action() -> None:
        state.clear_action("alpha")
        await state.refresh()

    events = await capture(bus, 1, action)

    project = cast(dict[str, object], events[0]["project"])
    assert project["name"] == "alpha"
    assert project["status"] == "running"


async def test_service_failures_are_swallowed_and_cache_is_kept() -> None:
    state, _registry, docker, _metrics, enrichment, _bus = make_state()
    await state.refresh()
    before = state.snapshot()

    docker.fail = True
    after = await state.refresh()
    assert after == before

    docker.fail = False
    enrichment.fail = True
    after_enrich_failure = await state.refresh()
    assert [item.name for item in after_enrich_failure] == ["alpha", "ddev-hub"]
    assert state.get("alpha") is not None


async def test_skeleton_publishes_added_before_enrichment_without_metrics() -> None:
    state, _registry, _docker, metrics, enrichment, bus = make_state()
    enrichment.block = asyncio.Event()
    stream, pending = subscribe(bus)
    await asyncio.sleep(0)

    task = asyncio.create_task(state.refresh(include_metrics=False, include_enrichment=True))
    events = [
        await asyncio.wait_for(pending, 1.0),
        await asyncio.wait_for(anext(stream), 1.0),
    ]

    assert [event["type"] for event in events] == ["project.added", "project.added"]
    assert metrics.calls == 0
    assert not task.done()

    enrichment.block.set()
    await asyncio.wait_for(task, 1.0)
    await stream.aclose()


async def test_lightweight_refresh_preserves_enrichment_and_size_fields() -> None:
    state, _registry, _docker, _metrics, _enrichment, _bus = make_state()
    await state.refresh()
    state.apply_sizes(
        {"alpha": SizeInfo(name="alpha", bytes=2048, label="2.0 KB", computed_at=1.0)}
    )

    await state.refresh(include_metrics=False, include_enrichment=False)

    alpha = state.get("alpha")
    assert alpha is not None
    assert alpha.urls == ["https://alpha.ddev.site"]
    assert alpha.cms == "drupal"
    assert alpha.disk_bytes == 2048
    assert alpha.disk_label == "2.0 KB"


async def test_enrichment_is_bounded_by_concurrency() -> None:
    settings = AgentSettings(site_name="ddev-hub")
    names = ["a", "b", "c", "d"]
    registry = FakeRegistry({name: make_entry(name) for name in names})
    docker = FakeDockerState(settings, {name: "running" for name in names})
    metrics = FakeMetrics()
    bus = EventBus()
    active = 0
    peak = 0
    started = asyncio.Event()
    release = asyncio.Event()

    class GatedEnrichment:
        async def enrich(
            self,
            entry: RegistryEntry,
            state: ProjectState,
            *,
            force: bool = False,
            include_describe: bool = True,
            refresh_files: bool = False,
        ) -> ProjectState:
            nonlocal active, peak
            _ = entry, force, include_describe, refresh_files
            active += 1
            peak = max(peak, active)
            if active >= 2:
                started.set()
            try:
                await release.wait()
            finally:
                active -= 1
            return state

    state = AgentState(
        settings,
        registry,
        docker,
        metrics,
        GatedEnrichment(),
        FakeSizes(),
        bus,
        enrich_concurrency=2,
    )
    task = asyncio.create_task(state.refresh(include_metrics=False))

    await asyncio.wait_for(started.wait(), 1.0)
    for _ in range(5):
        await asyncio.sleep(0)
    assert peak == 2

    release.set()
    await asyncio.wait_for(task, 1.0)


async def test_refresh_names_targets_only_selected_projects() -> None:
    state, _registry, _docker, _metrics, enrichment, _bus = make_state()
    await state.refresh(include_metrics=False, include_enrichment=False)
    enrichment.calls.clear()

    await state.refresh(include_metrics=False, names={"alpha"})

    assert [name for name, _force in enrichment.calls] == ["alpha"]


async def test_enrichment_publishes_updated_per_project() -> None:
    state, _registry, _docker, _metrics, _enrichment, bus = make_state()
    await state.refresh(include_metrics=False, include_enrichment=False)

    async def action() -> None:
        await state.refresh(include_metrics=False)

    events = await capture(bus, 2, action)

    assert [event["type"] for event in events] == ["project.updated", "project.updated"]
    assert set(project_payloads(events)) == {"alpha", "ddev-hub"}
