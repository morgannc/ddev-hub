"""Unit tests for :mod:`hub_web.state`.

Every test uses ``FakeAgentSource``: no Unix socket, Docker or ddev is touched.
The fake exposes a queue of events so tests drive the stream deterministically.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from copy import deepcopy

from hub_web.agent_client import AgentUnavailable
from hub_web.config import Settings
from hub_web.state import LiveState

Project = dict[str, object]


class FakeAgentSource:
    """In-memory stand-in for :class:`~hub_web.agent_client.AgentClient`."""

    def __init__(
        self,
        projects: list[Project],
        *,
        list_gate: asyncio.Event | None = None,
    ) -> None:
        self.projects: list[Project] = deepcopy(projects)
        self.events: asyncio.Queue[dict[str, object] | BaseException | None] = asyncio.Queue()
        self.list_calls = 0
        self.stream_calls = 0
        self.fail_list_count = 0
        self.stream_started = asyncio.Event()
        self.list_started = asyncio.Event()
        self.list_gate = list_gate

    async def list_projects(self) -> list[Project]:
        self.list_calls += 1
        snapshot = deepcopy(self.projects)
        self.list_started.set()
        if self.list_gate is not None and self.list_calls > 1:
            await self.list_gate.wait()
        if self.fail_list_count > 0:
            self.fail_list_count -= 1
            raise AgentUnavailable("agent down")
        return snapshot

    async def stream_events(self) -> AsyncIterator[dict[str, object]]:
        self.stream_calls += 1
        self.stream_started.set()
        while True:
            item = await self.events.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            yield item


class ManualClock:
    """Deterministic monotonic clock for retention tests."""

    def __init__(self, start: float = 1000.0) -> None:
        self.value = start

    def __call__(self) -> float:
        return self.value


async def _wait_until(predicate: Callable[[], bool], timeout: float = 1.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0)


async def _start(state: LiveState, fake: FakeAgentSource) -> None:
    await state.start()
    await _wait_until(lambda: state.agent_connected and fake.stream_started.is_set())


async def _live_subscription(
    state: LiveState,
) -> tuple[
    AsyncGenerator[tuple[int, dict[str, object]], None],
    asyncio.Future[tuple[int, dict[str, object]]],
]:
    subscription = state.subscribe()
    pending: asyncio.Future[tuple[int, dict[str, object]]] = asyncio.ensure_future(
        anext(subscription)
    )
    await _wait_until(lambda: len(state._subscribers) == 1)
    return subscription, pending


async def test_initial_load_sorts_projects_and_hides_self() -> None:
    fake = FakeAgentSource(
        [
            {"name": "beta"},
            {"name": "alpha"},
            {"name": "ddev-hub", "self": True},
        ]
    )
    state = LiveState(Settings(), fake)

    await _start(state, fake)
    try:
        assert [project["name"] for project in state.projects()] == ["alpha", "beta"]
        assert state.get_project("ddev-hub") is None
        assert state.get_project("alpha") == {"name": "alpha"}
        assert state.agent_connected is True
        assert fake.list_calls == 1
    finally:
        await state.stop()


async def test_project_added_updated_removed_update_state_and_publish() -> None:
    fake = FakeAgentSource([{"name": "alpha"}])
    state = LiveState(Settings(), fake)

    await _start(state, fake)
    subscription, pending = await _live_subscription(state)
    try:
        fake.events.put_nowait({"type": "project.added", "project": {"name": "gamma"}})
        event_id, event = await asyncio.wait_for(pending, 1.0)
        assert event_id == 1
        assert event == {"type": "project.added", "project": {"name": "gamma"}}
        await _wait_until(lambda: state.get_project("gamma") is not None)

        fake.events.put_nowait(
            {"type": "project.updated", "project": {"name": "gamma", "status": "running"}}
        )
        event_id, event = await asyncio.wait_for(anext(subscription), 1.0)
        assert event_id == 2
        assert event["type"] == "project.updated"
        await _wait_until(lambda: (state.get_project("gamma") or {}).get("status") == "running")

        fake.events.put_nowait({"type": "project.removed", "name": "gamma"})
        event_id, event = await asyncio.wait_for(anext(subscription), 1.0)
        assert event_id == 3
        assert event == {"type": "project.removed", "name": "gamma"}
        await _wait_until(lambda: state.get_project("gamma") is None)
    finally:
        await subscription.aclose()
        await state.stop()


async def test_self_and_excluded_projects_are_filtered_from_reads_and_events() -> None:
    fake = FakeAgentSource(
        [
            {"name": "alpha"},
            {"name": "hidden"},
            {"name": "ddev-hub", "self": True},
        ]
    )
    state = LiveState(Settings(), fake, excluded_projects={"hidden"})

    await _start(state, fake)
    subscription, pending = await _live_subscription(state)
    try:
        assert [project["name"] for project in state.projects()] == ["alpha"]
        assert state.get_project("hidden") is None
        assert state.get_project("ddev-hub") is None

        fake.events.put_nowait(
            {"type": "project.added", "project": {"name": "ddev-hub", "self": True}}
        )
        fake.events.put_nowait({"type": "project.added", "project": {"name": "hidden"}})
        fake.events.put_nowait(
            {
                "type": "metrics.projects",
                "projects": {
                    "alpha": {"cpu_percent": 1.0, "memory_mb": 2.0},
                    "hidden": {"cpu_percent": 3.0, "memory_mb": 4.0},
                    "ddev-hub": {"cpu_percent": 5.0, "memory_mb": 6.0},
                },
            }
        )
        fake.events.put_nowait({"type": "project.added", "project": {"name": "beta"}})

        event_id, event = await asyncio.wait_for(pending, 1.0)
        assert event_id == 1
        assert event["type"] == "metrics.projects"
        assert event["projects"] == {"alpha": {"cpu_percent": 1.0, "memory_mb": 2.0}}

        event_id, event = await asyncio.wait_for(anext(subscription), 1.0)
        assert event_id == 2
        assert event == {"type": "project.added", "project": {"name": "beta"}}

        state.set_excluded_projects({"beta"})
        assert state.get_project("beta") is None
        assert [project["name"] for project in state.projects()] == ["alpha", "hidden"]

        state.set_excluded_projects(set())
        assert state.get_project("beta") == {"name": "beta"}
        assert [project["name"] for project in state.projects()] == ["alpha", "beta", "hidden"]
    finally:
        pending.cancel()
        await subscription.aclose()
        await state.stop()


async def test_metrics_fill_rings_and_retention_prunes_old_samples() -> None:
    clock = ManualClock()
    fake = FakeAgentSource([{"name": "alpha"}, {"name": "ddev-hub", "self": True}])
    state = LiveState(Settings(), fake, clock=clock, retention_seconds=900.0)

    await _start(state, fake)
    try:
        fake.events.put_nowait(
            {"type": "metrics.host", "metrics": {"cpu_percent": 1.0, "timestamp": "t1"}}
        )
        await _wait_until(lambda: len(state.host_metrics()) == 1)

        clock.value += 10.0
        fake.events.put_nowait(
            {"type": "metrics.host", "metrics": {"cpu_percent": 2.0, "timestamp": "t2"}}
        )
        await _wait_until(lambda: len(state.host_metrics()) == 2)

        assert [sample["cpu_percent"] for sample in state.host_metrics(seconds=5.0)] == [2.0]

        fake.events.put_nowait(
            {
                "type": "metrics.projects",
                "projects": {
                    "alpha": {"cpu_percent": 12.5, "memory_mb": 64.0, "container_count": 1},
                    "ddev-hub": {"cpu_percent": 99.0, "memory_mb": 99.0},
                },
            }
        )
        await _wait_until(lambda: len(state.project_metrics("alpha")) == 1)
        assert (state.get_project("alpha") or {}).get("cpu_percent") == 12.5
        assert (state.get_project("alpha") or {}).get("memory_mb") == 64.0
        assert state.project_metrics("ddev-hub") == []

        clock.value += 1000.0
        assert state.host_metrics() == []
        assert state.project_metrics("alpha") == []
        assert len(state._host_samples) == 0
        assert len(state._project_samples["alpha"]) == 0

        state.set_excluded_projects({"alpha"})
        assert state.project_metrics("alpha") == []
    finally:
        await state.stop()


async def test_subscribe_replays_history_after_last_event_id_then_live() -> None:
    state = LiveState(Settings(), FakeAgentSource([]))
    state.publish_internal({"type": "notification", "key": "first"})
    state.publish_internal({"type": "notification", "key": "second"})

    subscription = state.subscribe(last_event_id=1)
    try:
        event_id, event = await asyncio.wait_for(anext(subscription), 1.0)
        assert event_id == 2
        assert event == {"type": "notification", "key": "second"}

        pending: asyncio.Future[tuple[int, dict[str, object]]] = asyncio.ensure_future(
            anext(subscription)
        )
        await asyncio.sleep(0)
        state.publish_internal({"type": "job.updated", "id": 7})

        event_id, event = await asyncio.wait_for(pending, 1.0)
        assert event_id == 3
        assert event == {"type": "job.updated", "id": 7}
        assert len(state._subscribers) == 1
    finally:
        await subscription.aclose()

    assert len(state._subscribers) == 0


async def test_reads_never_call_the_agent() -> None:
    fake = FakeAgentSource([{"name": "alpha"}])
    state = LiveState(Settings(), fake)

    await _start(state, fake)
    try:
        calls = (fake.list_calls, fake.stream_calls)
        assert [project["name"] for project in state.projects()] == ["alpha"]
        assert state.get_project("alpha") is not None
        assert state.host_metrics() == []
        assert state.project_metrics("alpha") == []
        assert (fake.list_calls, fake.stream_calls) == calls
    finally:
        await state.stop()


async def test_unknown_event_type_is_ignored() -> None:
    fake = FakeAgentSource([{"name": "alpha"}])
    state = LiveState(Settings(), fake)

    await _start(state, fake)
    subscription, pending = await _live_subscription(state)
    try:
        fake.events.put_nowait({"type": "mystery", "payload": True})
        fake.events.put_nowait({"type": "heartbeat", "timestamp": "t"})

        event_id, event = await asyncio.wait_for(pending, 1.0)
        assert event_id == 1
        assert event == {"type": "heartbeat", "timestamp": "t"}
    finally:
        pending.cancel()
        await subscription.aclose()
        await state.stop()


async def test_reconcile_discovers_project_created_before_subscription() -> None:
    fake = FakeAgentSource([{"name": "alpha"}])
    state = LiveState(Settings(), fake, reconcile_interval=0.01)

    await _start(state, fake)
    try:
        fake.projects = [{"name": "alpha"}, {"name": "gamma"}]

        await _wait_until(lambda: state.get_project("gamma") is not None)

        assert fake.list_calls >= 2
        assert [project["name"] for project in state.projects()] == ["alpha", "gamma"]
    finally:
        await state.stop()


async def test_reconcile_failure_keeps_cache_and_recovers() -> None:
    fake = FakeAgentSource([{"name": "alpha"}])
    state = LiveState(Settings(), fake, reconcile_interval=0.01)

    await _start(state, fake)
    try:
        baseline = fake.list_calls
        fake.fail_list_count = 1
        fake.projects = [{"name": "alpha"}, {"name": "beta"}]

        await _wait_until(lambda: fake.list_calls >= baseline + 1)

        assert state.get_project("alpha") == {"name": "alpha"}
        assert state.get_project("beta") is None
        assert state.agent_connected is True

        await _wait_until(lambda: state.get_project("beta") is not None)
        assert state.agent_connected is True
        assert fake.list_calls >= baseline + 2
    finally:
        await state.stop()


async def test_stop_cancels_the_reconcile_task() -> None:
    fake = FakeAgentSource([{"name": "alpha"}])
    state = LiveState(Settings(), fake, reconcile_interval=0.01)

    await _start(state, fake)
    reconcile_task = state._reconcile_task
    assert reconcile_task is not None

    await state.stop()

    assert reconcile_task.done()
    assert state._reconcile_task is None
    assert state.agent_connected is False


async def test_event_during_reconcile_is_not_lost() -> None:
    gate = asyncio.Event()
    fake = FakeAgentSource([{"name": "alpha"}], list_gate=gate)
    state = LiveState(Settings(), fake, reconcile_interval=0.01)

    await _start(state, fake)
    try:
        fake.list_started.clear()
        fake.projects = [
            {"name": "alpha"},
            {"name": "delta"},
            {"name": "gamma", "status": "stopped"},
        ]
        await _wait_until(lambda: fake.list_started.is_set())

        fake.events.put_nowait(
            {"type": "project.updated", "project": {"name": "gamma", "status": "running"}}
        )
        await _wait_until(lambda: (state.get_project("gamma") or {}).get("status") == "running")
        fake.projects = [
            {"name": "alpha"},
            {"name": "delta"},
            {"name": "gamma", "status": "running"},
        ]

        gate.set()

        await _wait_until(lambda: state.get_project("delta") is not None)
        assert state.get_project("alpha") == {"name": "alpha"}
        assert state.get_project("gamma") == {"name": "gamma", "status": "running"}
    finally:
        gate.set()
        await state.stop()
