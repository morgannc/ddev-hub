"""Unit tests for the background runtime.

Every service is a fake: no test imports the Docker SDK, calls ddev or reads
the host registry. Intervals are shortened to 10 ms so the loops run several
times before ``stop()``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import cast

from hub_agent.config import AgentSettings
from hub_agent.events import EventBus
from hub_agent.models import HostMetrics, ProjectMetrics, ProjectState
from hub_agent.registry import ChangeCallback, RegistryEntry
from hub_agent.runtime import AgentRuntime
from hub_agent.sizes import SizeInfo
from hub_agent.state import AgentState, build_default_runtime

INTERVAL = 0.01
SETTLE = 0.08


def make_entry(name: str) -> RegistryEntry:
    return RegistryEntry(
        name=name,
        approot=Path("/home") / name,
        docroot=None,
        type="php",
        outside_root=False,
        raw={},
    )


def make_host_metrics() -> HostMetrics:
    return HostMetrics(
        cpu_percent=10.0,
        memory_total_bytes=16_000,
        memory_used_bytes=4_000,
        memory_available_bytes=12_000,
        memory_percent=25.0,
        load_average=[0.1, 0.2, 0.3],
        disks=[],
        timestamp="2026-01-01T00:00:00+00:00",
    )


class FakeRegistry:
    def __init__(self, entries: Mapping[str, RegistryEntry]) -> None:
        self.entries: dict[str, RegistryEntry] = dict(entries)
        self.on_change: ChangeCallback | None = None
        self.refresh_calls = 0
        self.started = 0
        self.stopped = 0
        self.closed = 0

    def snapshot(self) -> Mapping[str, RegistryEntry]:
        return dict(self.entries)

    async def refresh(self) -> Mapping[str, RegistryEntry]:
        self.refresh_calls += 1
        return dict(self.entries)

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1

    async def wait_closed(self) -> None:
        self.closed += 1


class FakeState:
    def __init__(self, bus: EventBus) -> None:
        self._bus = bus
        self.refresh_calls: list[dict[str, object]] = []
        self.host_metrics: list[HostMetrics] = []
        self.project_metrics: list[dict[str, ProjectMetrics]] = []
        self.size_updates: list[dict[str, SizeInfo]] = []
        self.heartbeats = 0
        self.registry_changes = 0
        self.docker_events = 0

    @property
    def event_bus(self) -> EventBus:
        return self._bus

    def snapshot(self) -> list[ProjectState]:
        return []

    def registry_snapshot(self) -> Mapping[str, RegistryEntry]:
        return {}

    def get(self, name: str) -> ProjectState | None:
        _ = name
        return None

    async def rescan(self) -> list[ProjectState]:
        return []

    async def refresh(
        self,
        *,
        force_describe: bool = False,
        include_metrics: bool = True,
        include_enrichment: bool = True,
        include_describe: bool = True,
        refresh_files: bool = False,
        names: Collection[str] | None = None,
    ) -> list[ProjectState]:
        self.refresh_calls.append(
            {
                "force_describe": force_describe,
                "include_metrics": include_metrics,
                "include_enrichment": include_enrichment,
                "include_describe": include_describe,
                "refresh_files": refresh_files,
                "names": names,
            }
        )
        return []

    async def on_registry_change(self, snapshot: Mapping[str, RegistryEntry]) -> None:
        _ = snapshot
        self.registry_changes += 1

    async def on_docker_event(self, event: object) -> None:
        _ = event
        self.docker_events += 1

    def apply_host_metrics(self, metrics: HostMetrics) -> None:
        self.host_metrics.append(metrics)

    def apply_project_metrics(self, metrics: Mapping[str, ProjectMetrics]) -> None:
        self.project_metrics.append(dict(metrics))

    def apply_sizes(self, sizes: Mapping[str, SizeInfo]) -> None:
        self.size_updates.append(dict(sizes))

    def publish_heartbeat(self) -> None:
        self.heartbeats += 1


class FakeMetrics:
    def __init__(self) -> None:
        self.host_calls = 0
        self.project_calls = 0
        self.fail_host = False

    async def host(self) -> HostMetrics:
        self.host_calls += 1
        if self.fail_host:
            raise RuntimeError("host probe down")
        return make_host_metrics()

    async def projects(
        self,
        registry: Mapping[str, RegistryEntry],
    ) -> Mapping[str, ProjectMetrics]:
        self.project_calls += 1
        return {
            name: ProjectMetrics(cpu_percent=1.5, memory_mb=12.0, container_count=1)
            for name in registry
        }


class FakeSizes:
    def __init__(self) -> None:
        self.calls = 0
        self.limits: list[int | None] = []

    def should_refresh(self, name: str) -> bool:
        _ = name
        return True

    async def refresh(
        self,
        registry: Mapping[str, RegistryEntry],
        *,
        force: bool = False,
        limit: int | None = None,
    ) -> Mapping[str, SizeInfo]:
        _ = force
        self.calls += 1
        self.limits.append(limit)
        return {
            name: SizeInfo(name=name, bytes=128, label="128 B", computed_at=0.0)
            for name in registry
        }


class FakeWatcher:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0
        self.closed = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1

    async def wait_closed(self) -> None:
        self.closed += 1


def build_runtime() -> tuple[
    AgentRuntime,
    FakeState,
    FakeRegistry,
    FakeMetrics,
    FakeSizes,
    FakeWatcher,
]:
    registry = FakeRegistry({"alpha": make_entry("alpha"), "beta": make_entry("beta")})
    state = FakeState(EventBus())
    metrics = FakeMetrics()
    sizes = FakeSizes()
    watcher = FakeWatcher()
    runtime = AgentRuntime(
        AgentSettings(),
        state,
        registry,
        metrics,
        sizes,
        docker_watcher=watcher,
        host_interval=INTERVAL,
        projects_interval=INTERVAL,
        describe_interval=INTERVAL,
        sizes_interval=INTERVAL,
        heartbeat_interval=INTERVAL,
    )
    return runtime, state, registry, metrics, sizes, watcher


async def test_start_runs_every_loop_and_stop_cleans_up() -> None:
    runtime, state, registry, metrics, sizes, watcher = build_runtime()

    await runtime.start()
    await asyncio.sleep(SETTLE)
    await runtime.stop()

    assert registry.started == 1
    assert watcher.started == 1
    assert registry.refresh_calls >= 1
    assert metrics.host_calls >= 1
    assert metrics.project_calls >= 1
    assert sizes.calls >= 1
    assert state.host_metrics
    assert state.project_metrics
    assert state.size_updates
    assert any(
        call["include_describe"] is True and call["include_enrichment"] is True
        for call in state.refresh_calls
    )
    assert all(call["include_metrics"] is False for call in state.refresh_calls)
    assert state.heartbeats >= 1

    assert registry.stopped == 1
    assert registry.closed == 1
    assert watcher.stopped == 1
    assert watcher.closed == 1
    assert runtime._tasks == []


async def test_one_failing_service_does_not_stop_other_loops() -> None:
    runtime, state, _registry, metrics, sizes, _watcher = build_runtime()
    metrics.fail_host = True

    await runtime.start()
    await asyncio.sleep(SETTLE)
    await runtime.stop()

    assert metrics.host_calls >= 1
    assert state.host_metrics == []
    assert metrics.project_calls >= 1
    assert state.project_metrics
    assert sizes.calls >= 1
    assert state.heartbeats >= 1


async def test_stop_is_idempotent() -> None:
    runtime, _state, registry, _metrics, _sizes, watcher = build_runtime()

    await runtime.stop()
    assert registry.stopped == 0
    assert watcher.stopped == 0

    await runtime.start()
    await asyncio.sleep(INTERVAL * 2)
    await runtime.stop()
    await runtime.stop()

    assert registry.stopped == 1
    assert watcher.stopped == 1


def test_build_default_runtime_shares_the_state_components() -> None:
    runtime = build_default_runtime(AgentSettings())
    state = cast(AgentState, runtime.state)

    assert runtime.registry is state.registry
    assert runtime.state.event_bus is state.event_bus


class GatedSkeletonState(FakeState):
    def __init__(self, bus: EventBus, gate: asyncio.Event) -> None:
        super().__init__(bus)
        self.gate = gate
        self.skeleton_entered = asyncio.Event()
        self._skeleton_gated = False

    async def refresh(
        self,
        *,
        force_describe: bool = False,
        include_metrics: bool = True,
        include_enrichment: bool = True,
        include_describe: bool = True,
        refresh_files: bool = False,
        names: Collection[str] | None = None,
    ) -> list[ProjectState]:
        calls = await super().refresh(
            force_describe=force_describe,
            include_metrics=include_metrics,
            include_enrichment=include_enrichment,
            include_describe=include_describe,
            refresh_files=refresh_files,
            names=names,
        )
        if not include_metrics and not include_enrichment and not self._skeleton_gated:
            self._skeleton_gated = True
            self.skeleton_entered.set()
            await self.gate.wait()
        return calls


async def test_loops_wait_for_the_skeleton_before_running() -> None:
    gate = asyncio.Event()
    registry = FakeRegistry({"alpha": make_entry("alpha")})
    state = GatedSkeletonState(EventBus(), gate)
    metrics = FakeMetrics()
    sizes = FakeSizes()
    watcher = FakeWatcher()
    runtime = AgentRuntime(
        AgentSettings(),
        state,
        registry,
        metrics,
        sizes,
        docker_watcher=watcher,
        host_interval=INTERVAL,
        projects_interval=INTERVAL,
        describe_interval=INTERVAL,
        sizes_interval=INTERVAL,
        heartbeat_interval=INTERVAL,
    )

    await runtime.start()
    await asyncio.wait_for(state.skeleton_entered.wait(), 1.0)

    assert not runtime._ready.is_set()
    assert metrics.host_calls == 0
    assert metrics.project_calls == 0
    assert sizes.calls == 0
    assert state.heartbeats == 0

    gate.set()
    await asyncio.sleep(SETTLE)

    assert runtime._ready.is_set()
    assert metrics.host_calls >= 1
    assert state.heartbeats >= 1
    await runtime.stop()


async def test_sizes_loop_passes_the_configured_limit() -> None:
    runtime, _state, _registry, _metrics, sizes, _watcher = build_runtime()

    await runtime.start()
    await asyncio.sleep(SETTLE)
    await runtime.stop()

    assert sizes.limits
    assert all(limit == AgentSettings().sizes_per_tick for limit in sizes.limits)


async def test_initial_delays_postpone_the_warm_loops() -> None:
    delay = 0.15
    registry = FakeRegistry({"alpha": make_entry("alpha")})
    state = FakeState(EventBus())
    metrics = FakeMetrics()
    sizes = FakeSizes()
    watcher = FakeWatcher()
    runtime = AgentRuntime(
        AgentSettings(),
        state,
        registry,
        metrics,
        sizes,
        docker_watcher=watcher,
        host_interval=INTERVAL,
        projects_interval=INTERVAL,
        describe_interval=INTERVAL,
        sizes_interval=INTERVAL,
        heartbeat_interval=INTERVAL,
        startup_projects_delay=delay,
        startup_describe_delay=delay,
        startup_sizes_delay=delay,
    )

    await runtime.start()
    await asyncio.sleep(0.05)
    assert runtime._ready.is_set()
    initial_calls = len(state.refresh_calls)
    assert sizes.calls == 0
    assert metrics.project_calls == 0

    await asyncio.sleep(0.05)
    assert len(state.refresh_calls) == initial_calls
    assert sizes.calls == 0

    await asyncio.sleep(delay)
    assert sizes.calls >= 1
    assert metrics.project_calls >= 1
    assert len(state.refresh_calls) > initial_calls
    await runtime.stop()


async def test_startup_uses_a_skeleton_pass_without_metrics() -> None:
    runtime, state, _registry, _metrics, _sizes, _watcher = build_runtime()

    await runtime.start()
    await asyncio.sleep(SETTLE)
    await runtime.stop()

    skeleton = [call for call in state.refresh_calls if call["include_enrichment"] is False]
    static = [
        call
        for call in state.refresh_calls
        if call["include_enrichment"] is True and call["include_describe"] is False
    ]
    assert len(skeleton) == 1
    assert skeleton[0]["include_metrics"] is False
    assert skeleton[0]["force_describe"] is False
    assert static
    assert all(call["include_metrics"] is False for call in state.refresh_calls)
