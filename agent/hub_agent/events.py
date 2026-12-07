"""Agregated event bus and NDJSON formatting (SPECS §5.2).

The agent publishes a small set of typed events on an in-memory bus; the
``/v1/events`` route subscribes and serialises them as NDJSON. The
bus itself performs no I/O and knows nothing about Docker, the registry or the
web layer.

Publishing never blocks: a subscriber that falls behind loses its oldest
pending event instead of stalling the producer.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import suppress
from typing import cast

logger = logging.getLogger("hub_agent.events")

EVENT_QUEUE_MAXSIZE = 256

type Event = dict[str, object]


def format_ndjson(event: Event) -> str:
    """Serialise one event as a compact JSON line.

    The caller converts Pydantic models with ``model_dump(mode="json")`` first;
    this function only handles plain JSON-compatible values.
    """
    return json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n"


class EventBus:
    """Fan-out of :type:`Event` to asyncio queues, one per subscriber."""

    def __init__(self) -> None:
        self._queues: set[asyncio.Queue[Event]] = set()

    @property
    def subscriber_count(self) -> int:
        """Number of generators currently subscribed (used by the tests)."""
        return len(self._queues)

    async def subscribe(self) -> AsyncIterator[Event]:
        """Yield events until the consumer stops iterating or closes the stream.

        The queue is registered when iteration starts and always removed in the
        ``finally`` block, so a disconnected client cannot leak a subscriber.
        """
        queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=EVENT_QUEUE_MAXSIZE)
        self._queues.add(queue)
        try:
            while True:
                yield await queue.get()
        finally:
            self._queues.discard(queue)

    def publish(self, event: Event) -> None:
        """Deliver a defensive copy of ``event`` to every subscriber.

        When a queue is full its oldest event is dropped before the new one is
        enqueued; the call never awaits and never blocks the producer.
        """
        payload = dict(event)
        for queue in tuple(self._queues):
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            try:
                queue.put_nowait(dict(payload))
            except asyncio.QueueFull:  # pragma: no cover - defensive
                logger.debug("event queue full; event dropped")


async def event_stream(bus: EventBus) -> AsyncIterator[str]:
    """Yield every bus event as an NDJSON line until the consumer closes it.

    Closing the generator (client disconnect) explicitly closes the bus
    subscription, so the subscriber queue is removed even though an ``async
    for`` loop does not close its iterator on early exit.
    """
    subscription = cast(AsyncGenerator[Event, None], bus.subscribe())
    try:
        async for event in subscription:
            yield format_ndjson(event)
    finally:
        await subscription.aclose()
