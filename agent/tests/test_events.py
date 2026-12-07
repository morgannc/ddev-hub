"""Unit tests for the Docker event stream.

No test loads the Docker SDK or talks to a daemon: a ``FakeSource`` (and a
``FlakySource`` for reconnection) supplies raw event mappings.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping

import pytest

from hub_agent.docker_events import (
    ContainerEvent,
    DockerEventWatcher,
    parse_docker_event,
)


def make_event(
    action: object,
    *,
    event_type: object = "container",
    platform: object = "ddev",
    site: object = "alpha",
) -> dict[str, object]:
    attributes: dict[str, object] = {
        "com.ddev.approot": "/home/alpha",
        "com.docker.compose.service": "web",
    }
    if platform is not None:
        attributes["com.ddev.platform"] = platform
    if site is not None:
        attributes["com.ddev.site-name"] = site
    return {
        "Type": event_type,
        "Action": action,
        "Actor": {"ID": "container-1", "Attributes": attributes},
        "timeNano": 123,
    }


class FakeSource:
    """DockerEventSource double yielding a fixed list then holding open."""

    def __init__(self, events: list[Mapping[str, object]] | None = None) -> None:
        self._events = list(events or [])
        self.calls = 0
        self._hold = asyncio.Event()

    def release(self) -> None:
        self._hold.set()

    async def events(self) -> AsyncIterator[Mapping[str, object]]:
        self.calls += 1
        for event in self._events:
            yield event
        await self._hold.wait()


class FlakySource:
    """Fails its first ``failures`` connections, then yields events."""

    def __init__(
        self,
        events: list[Mapping[str, object]] | None = None,
        *,
        failures: int = 1,
    ) -> None:
        self._events = list(events or [])
        self._failures = failures
        self.calls = 0
        self._hold = asyncio.Event()

    async def events(self) -> AsyncIterator[Mapping[str, object]]:
        self.calls += 1
        if self.calls <= self._failures:
            raise RuntimeError("event stream unavailable")
        for event in self._events:
            yield event
        await self._hold.wait()


class QueueSource:
    """DockerEventSource double fed on demand via :meth:`push`."""

    def __init__(self) -> None:
        self._queue: asyncio.Queue[Mapping[str, object]] = asyncio.Queue()
        self.calls = 0

    async def push(self, event: Mapping[str, object]) -> None:
        await self._queue.put(event)

    async def events(self) -> AsyncIterator[Mapping[str, object]]:
        self.calls += 1
        while True:
            yield await self._queue.get()


def watcher_tasks() -> list[asyncio.Task[object]]:
    """Return any still-running watcher or flush tasks."""
    return [task for task in asyncio.all_tasks() if task.get_name().startswith("hub-docker-events")]


@pytest.mark.parametrize(
    ("action", "expected_action", "expected_health"),
    [
        ("start", "start", None),
        ("stop", "stop", None),
        ("die", "die", None),
        ("destroy", "destroy", None),
        ("health_status: healthy", "health_status", "healthy"),
        ("health_status: unhealthy", "health_status", "unhealthy"),
    ],
)
def test_parse_retains_supported_actions(
    action: str,
    expected_action: str,
    expected_health: str | None,
) -> None:
    parsed = parse_docker_event(make_event(action))

    assert parsed is not None
    assert parsed.action == expected_action
    assert parsed.health == expected_health
    assert parsed.container_id == "container-1"
    assert parsed.site_name == "alpha"
    assert parsed.approot == "/home/alpha"
    assert parsed.service == "web"
    assert parsed.time_ns == 123
    assert parsed.labels["com.ddev.platform"] == "ddev"


@pytest.mark.parametrize(
    "event",
    [
        make_event("start", event_type="image"),
        make_event("start", platform=None),
        make_event("start", site=None),
        make_event("start", site=""),
        make_event("exec_start: /bin/sh"),
        {},
        {"Type": "container", "Action": "start"},
        {"Type": "container", "Action": "start", "Actor": {"ID": "x"}},
    ],
)
def test_parse_rejects_non_ddev_or_unsupported(
    event: Mapping[str, object],
) -> None:
    assert parse_docker_event(event) is None


async def test_watcher_dispatches_valid_events_in_order() -> None:
    source = FakeSource(
        [
            make_event("start", site="alpha"),
            make_event("stop", site="beta"),
            make_event("health_status: unhealthy", site="gamma"),
        ]
    )
    received: list[ContainerEvent] = []
    done = asyncio.Event()

    async def on_event(event: ContainerEvent) -> None:
        received.append(event)
        if len(received) == 3:
            done.set()

    watcher = DockerEventWatcher(source, on_event, reconnect_delay=0.01, debounce_seconds=0.02)
    watcher.start()
    try:
        await asyncio.wait_for(done.wait(), timeout=2)
    finally:
        watcher.stop()
        await watcher.wait_closed()

    assert [event.action for event in received] == ["start", "stop", "health_status"]
    assert received[2].health == "unhealthy"
    assert source.calls == 1


async def test_watcher_ignores_invalid_events() -> None:
    source = FakeSource(
        [
            make_event("exec_start: /bin/sh", site="alpha"),
            make_event("start", site="alpha"),
            make_event("start", event_type="network", site="alpha"),
            make_event("die", site="beta"),
        ]
    )
    received: list[ContainerEvent] = []
    done = asyncio.Event()

    async def on_event(event: ContainerEvent) -> None:
        received.append(event)
        if len(received) == 2:
            done.set()

    watcher = DockerEventWatcher(source, on_event, reconnect_delay=0.01, debounce_seconds=0.02)
    watcher.start()
    try:
        await asyncio.wait_for(done.wait(), timeout=2)
    finally:
        watcher.stop()
        await watcher.wait_closed()

    assert [event.action for event in received] == ["start", "die"]


async def test_watcher_reconnects_after_stream_error() -> None:
    source = FlakySource([make_event("start")], failures=1)
    received: list[ContainerEvent] = []
    done = asyncio.Event()

    async def on_event(event: ContainerEvent) -> None:
        received.append(event)
        done.set()

    watcher = DockerEventWatcher(source, on_event, reconnect_delay=0.01, debounce_seconds=0.01)
    watcher.start()
    try:
        await asyncio.wait_for(done.wait(), timeout=2)
    finally:
        watcher.stop()
        await watcher.wait_closed()

    assert source.calls >= 2
    assert [event.action for event in received] == ["start"]


async def test_stop_terminates_watcher_without_leaks() -> None:
    source = FakeSource()

    async def on_event(event: ContainerEvent) -> None:
        raise AssertionError("no event expected")

    watcher = DockerEventWatcher(source, on_event)
    watcher.start()
    await asyncio.sleep(0.05)
    watcher.stop()
    await asyncio.wait_for(watcher.wait_closed(), timeout=1)

    assert watcher_tasks() == []


async def test_rapid_events_for_one_site_coalesce_to_last() -> None:
    source = FakeSource(
        [
            make_event("start", site="alpha"),
            make_event("health_status: starting", site="alpha"),
            make_event("health_status: healthy", site="alpha"),
        ]
    )
    received: list[ContainerEvent] = []
    done = asyncio.Event()

    async def on_event(event: ContainerEvent) -> None:
        received.append(event)
        done.set()

    watcher = DockerEventWatcher(source, on_event, reconnect_delay=0.01, debounce_seconds=0.02)
    watcher.start()
    try:
        await asyncio.wait_for(done.wait(), timeout=2)
        await asyncio.sleep(0.05)
    finally:
        watcher.stop()
        await watcher.wait_closed()

    assert len(received) == 1
    assert received[0].action == "health_status"
    assert received[0].health == "healthy"


async def test_rapid_events_for_two_sites_dispatch_once_each() -> None:
    source = FakeSource(
        [
            make_event("start", site="alpha"),
            make_event("start", site="beta"),
            make_event("health_status: healthy", site="alpha"),
            make_event("stop", site="beta"),
        ]
    )
    received: list[ContainerEvent] = []
    done = asyncio.Event()

    async def on_event(event: ContainerEvent) -> None:
        received.append(event)
        if len(received) == 2:
            done.set()

    watcher = DockerEventWatcher(source, on_event, reconnect_delay=0.01, debounce_seconds=0.02)
    watcher.start()
    try:
        await asyncio.wait_for(done.wait(), timeout=2)
    finally:
        watcher.stop()
        await watcher.wait_closed()

    assert [event.site_name for event in received] == ["alpha", "beta"]
    assert [event.action for event in received] == ["health_status", "stop"]


async def test_callback_error_is_isolated_and_later_events_arrive() -> None:
    source = QueueSource()
    received: list[ContainerEvent] = []
    done = asyncio.Event()

    async def on_event(event: ContainerEvent) -> None:
        if event.site_name == "alpha":
            raise RuntimeError("callback failure")
        received.append(event)
        done.set()

    watcher = DockerEventWatcher(source, on_event, reconnect_delay=0.01, debounce_seconds=0.02)
    watcher.start()
    try:
        await source.push(make_event("start", site="alpha"))
        await asyncio.sleep(0.05)
        await source.push(make_event("start", site="beta"))
        await asyncio.wait_for(done.wait(), timeout=2)
    finally:
        watcher.stop()
        await watcher.wait_closed()

    assert [event.site_name for event in received] == ["beta"]


async def test_stop_with_pending_flush_exits_cleanly() -> None:
    source = FakeSource([make_event("start", site="alpha")])
    received: list[ContainerEvent] = []

    async def on_event(event: ContainerEvent) -> None:
        received.append(event)

    watcher = DockerEventWatcher(source, on_event, reconnect_delay=0.01, debounce_seconds=0.2)
    watcher.start()
    await asyncio.sleep(0.02)
    watcher.stop()
    await asyncio.wait_for(watcher.wait_closed(), timeout=1)

    assert received == []
    assert watcher_tasks() == []


async def test_events_separated_by_window_flush_separately() -> None:
    source = QueueSource()
    received: list[ContainerEvent] = []
    done = asyncio.Event()

    async def on_event(event: ContainerEvent) -> None:
        received.append(event)
        if len(received) == 2:
            done.set()

    watcher = DockerEventWatcher(source, on_event, reconnect_delay=0.01, debounce_seconds=0.02)
    watcher.start()
    try:
        await source.push(make_event("start", site="alpha"))
        await asyncio.sleep(0.08)
        await source.push(make_event("die", site="alpha"))
        await asyncio.wait_for(done.wait(), timeout=2)
    finally:
        watcher.stop()
        await watcher.wait_closed()

    assert [event.action for event in received] == ["start", "die"]
