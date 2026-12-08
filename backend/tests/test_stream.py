"""Tests for the SSE session-revalidation helpers.

The timer is driven by an explicit ``interval`` so these tests stay fast and
deterministic; no HTTP layer, database or agent is involved here.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from hub_web.routes.stream import with_session_revalidation


async def _collect(frames: AsyncIterator[int]) -> list[int]:
    return [item async for item in frames]


async def test_revalidation_stops_busy_stream_and_closes_upstream() -> None:
    closed = False

    async def frames() -> AsyncIterator[int]:
        nonlocal closed
        try:
            index = 0
            while True:
                yield index
                index += 1
                await asyncio.sleep(0.01)
        finally:
            closed = True

    calls = 0

    def is_valid() -> bool:
        nonlocal calls
        calls += 1
        return calls < 3

    wrapped = with_session_revalidation(frames(), is_valid=is_valid, interval=0.05)
    received = await asyncio.wait_for(_collect(wrapped), timeout=2)

    assert closed is True
    assert calls >= 3
    assert received == list(range(len(received)))
    assert received


async def test_revalidation_stops_idle_stream_without_items() -> None:
    closed = False

    async def frames() -> AsyncIterator[int]:
        nonlocal closed
        try:
            await asyncio.sleep(10)
            yield 0
        finally:
            closed = True

    wrapped = with_session_revalidation(frames(), is_valid=lambda: False, interval=0.05)
    received = await asyncio.wait_for(_collect(wrapped), timeout=2)

    assert received == []
    assert closed is True


async def test_revalidation_forwards_items_while_session_stays_valid() -> None:
    async def frames() -> AsyncIterator[int]:
        for value in (1, 2, 3):
            yield value
            await asyncio.sleep(0.02)

    wrapped = with_session_revalidation(frames(), is_valid=lambda: True, interval=0.05)
    received = await asyncio.wait_for(_collect(wrapped), timeout=2)

    assert received == [1, 2, 3]
