"""Unit tests for the event bus and NDJSON formatting.

The bus is pure asyncio: no Docker, ddev or network access is involved.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import cast

import pytest

from hub_agent.events import EVENT_QUEUE_MAXSIZE, Event, EventBus, format_ndjson


async def _next(stream: AsyncGenerator[Event, None]) -> Event:
    return await anext(stream)


def subscribe(bus: EventBus) -> tuple[AsyncGenerator[Event, None], asyncio.Task[Event]]:
    stream = cast(AsyncGenerator[Event, None], bus.subscribe())
    return stream, asyncio.create_task(_next(stream))


async def test_subscriber_receives_events_in_order() -> None:
    bus = EventBus()
    stream, first = subscribe(bus)
    await asyncio.sleep(0)
    assert bus.subscriber_count == 1

    bus.publish({"type": "one", "value": 1})
    bus.publish({"type": "two", "value": 2})
    bus.publish({"type": "three", "value": 3})

    assert await asyncio.wait_for(first, 1.0) == {"type": "one", "value": 1}
    assert await asyncio.wait_for(anext(stream), 1.0) == {"type": "two", "value": 2}
    assert await asyncio.wait_for(anext(stream), 1.0) == {"type": "three", "value": 3}
    await stream.aclose()
    assert bus.subscriber_count == 0


async def test_subscriber_removed_when_generator_closes() -> None:
    bus = EventBus()
    stream, pending = subscribe(bus)
    await asyncio.sleep(0)
    assert bus.subscriber_count == 1

    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert bus.subscriber_count == 0
    await stream.aclose()


async def test_full_queue_drops_oldest_without_blocking() -> None:
    bus = EventBus()
    stream, pending = subscribe(bus)
    await asyncio.sleep(0)

    bus.publish({"type": "primer"})
    assert await asyncio.wait_for(pending, 1.0) == {"type": "primer"}

    total = EVENT_QUEUE_MAXSIZE + 44
    for index in range(total):
        bus.publish({"type": "tick", "index": index})

    received = [await asyncio.wait_for(anext(stream), 1.0) for _ in range(EVENT_QUEUE_MAXSIZE)]
    assert len(received) == EVENT_QUEUE_MAXSIZE
    assert received[0] == {"type": "tick", "index": 44}
    assert received[-1] == {"type": "tick", "index": total - 1}
    await stream.aclose()


async def test_subscriber_count_tracks_multiple_subscribers() -> None:
    bus = EventBus()
    first, first_pending = subscribe(bus)
    second, second_pending = subscribe(bus)
    await asyncio.sleep(0)
    assert bus.subscriber_count == 2

    bus.publish({"type": "broadcast"})
    assert await asyncio.wait_for(first_pending, 1.0) == {"type": "broadcast"}
    assert await asyncio.wait_for(second_pending, 1.0) == {"type": "broadcast"}

    await first.aclose()
    await second.aclose()
    assert bus.subscriber_count == 0


async def test_publish_sends_independent_copies() -> None:
    bus = EventBus()
    first, first_pending = subscribe(bus)
    second, second_pending = subscribe(bus)
    await asyncio.sleep(0)

    event: Event = {"type": "project.removed", "name": "alpha"}
    bus.publish(event)
    event["name"] = "mutated"

    received_first = await asyncio.wait_for(first_pending, 1.0)
    received_second = await asyncio.wait_for(second_pending, 1.0)
    received_first["name"] = "changed"

    assert received_second == {"type": "project.removed", "name": "alpha"}
    await first.aclose()
    await second.aclose()


def test_format_ndjson_is_one_compact_line() -> None:
    line = format_ndjson({"type": "heartbeat", "timestamp": "2026-01-01T00:00:00+00:00"})

    assert line.endswith("\n")
    assert line.count("\n") == 1
    assert " " not in line
    assert json.loads(line) == {
        "type": "heartbeat",
        "timestamp": "2026-01-01T00:00:00+00:00",
    }
