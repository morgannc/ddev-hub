"""Reconnection tests for :mod:`hub_web.state`.

The fake agent fails the stream or the project list on demand. No Unix socket,
Docker or ddev is involved; backoff sleeps are short so the suite stays fast.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from copy import deepcopy

from hub_web.agent_client import AgentUnavailable
from hub_web.config import Settings
from hub_web.state import LiveState

Project = dict[str, object]


class FakeAgentSource:
    """In-memory agent whose stream can fail or end on demand."""

    def __init__(self, projects: list[Project]) -> None:
        self.projects: list[Project] = deepcopy(projects)
        self.events: asyncio.Queue[dict[str, object] | BaseException | None] = asyncio.Queue()
        self.list_calls = 0
        self.stream_calls = 0
        self.fail_list_count = 0
        self.stream_started = asyncio.Event()

    async def list_projects(self) -> list[Project]:
        self.list_calls += 1
        if self.fail_list_count > 0:
            self.fail_list_count -= 1
            raise AgentUnavailable("agent down")
        return deepcopy(self.projects)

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


async def _wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0)


def _state(fake: FakeAgentSource) -> LiveState:
    return LiveState(
        Settings(),
        fake,
        backoff_initial=0.01,
        backoff_max=0.05,
    )


async def test_stream_failure_reconnects_and_reloads_projects() -> None:
    fake = FakeAgentSource([{"name": "alpha"}])
    state = _state(fake)

    await state.start()
    try:
        await _wait_until(lambda: state.agent_connected and fake.stream_calls == 1)

        fake.projects = [{"name": "alpha"}, {"name": "beta"}]
        fake.events.put_nowait(AgentUnavailable("socket closed"))
        await _wait_until(lambda: not state.agent_connected)
        await _wait_until(
            lambda: state.agent_connected and fake.list_calls >= 2 and fake.stream_calls >= 2
        )

        assert [project["name"] for project in state.projects()] == ["alpha", "beta"]
        assert fake.list_calls >= 2
    finally:
        await state.stop()

    assert state.agent_connected is False


async def test_normal_stream_end_reconnects() -> None:
    fake = FakeAgentSource([{"name": "alpha"}])
    state = _state(fake)

    await state.start()
    try:
        await _wait_until(lambda: state.agent_connected and fake.stream_calls == 1)

        fake.events.put_nowait(None)
        await _wait_until(
            lambda: state.agent_connected and fake.list_calls >= 2 and fake.stream_calls >= 2
        )

        assert [project["name"] for project in state.projects()] == ["alpha"]
        assert fake.list_calls >= 2
    finally:
        await state.stop()


async def test_list_failure_is_retried_then_connected() -> None:
    fake = FakeAgentSource([{"name": "alpha"}])
    fake.fail_list_count = 1
    state = _state(fake)

    await state.start()
    try:
        await _wait_until(
            lambda: state.agent_connected and fake.list_calls >= 2 and fake.stream_calls >= 1
        )

        assert state.agent_connected is True
        assert [project["name"] for project in state.projects()] == ["alpha"]
    finally:
        await state.stop()


async def test_stop_cancels_the_background_loop() -> None:
    fake = FakeAgentSource([{"name": "alpha"}])
    state = _state(fake)

    await state.start()
    await _wait_until(lambda: state.agent_connected and fake.stream_calls == 1)

    await state.stop()

    assert state.agent_connected is False
    assert state._task is None
