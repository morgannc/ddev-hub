"""Server-Sent Events endpoint backed by :class:`~hub_web.state.LiveState`.

The browser receives every live event as one SSE frame: the id is the
monotonic counter assigned by ``LiveState``, the event name is the agent event
type and the data is the raw JSON payload. No text is translated and nothing
is injected into HTML: the frontend decides how to render a frame.

Closing the client cancels the generator, whose ``finally`` block removes the
subscriber from the fan-out. The 15-second ping keeps idle connections alive.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing

from sse_starlette.sse import EventSourceResponse

from ..state import LiveState
from .stream import with_session_revalidation

_PING_SECONDS = 15


async def sse_events(
    live_state: LiveState,
    last_event_id: int | None,
) -> AsyncIterator[dict[str, str]]:
    """Turn ``LiveState`` events into SSE frames.

    ``last_event_id`` is passed to :meth:`LiveState.subscribe`, which replays
    the buffered history after that id before yielding live events.
    """
    async with aclosing(live_state.subscribe(last_event_id)) as events:
        async for event_id, payload in events:
            yield {
                "id": str(event_id),
                "event": str(payload.get("type", "message")),
                "data": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            }


def build_event_response(
    live_state: LiveState,
    last_event_id: int | None,
    *,
    is_valid: Callable[[], bool] | None = None,
) -> EventSourceResponse:
    """Build the SSE response with the headers proxies must not buffer.

    When ``is_valid`` is provided the frame generator is wrapped so the stream
    closes as soon as the session stops being valid.
    """
    frames = sse_events(live_state, last_event_id)
    stream = frames if is_valid is None else with_session_revalidation(frames, is_valid=is_valid)
    return EventSourceResponse(
        stream,
        ping=_PING_SECONDS,
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
