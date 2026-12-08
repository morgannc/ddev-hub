"""Keep long-lived SSE streams tied to a live session.

A stream is authenticated once when it opens. A logout, a user deletion or
deactivation, or "revoke sessions" must also end streams that are already
open. :func:`with_session_revalidation` forwards frames unchanged but closes
the upstream generator as soon as the session stops being valid.

The check runs on a :data:`SESSION_REVALIDATE_SECONDS` timer rather than per
frame, so an idle stream is revalidated on schedule and a busy one is not
revalidated more often than the interval. Revalidation never extends the
session: it resolves the token with ``touch=False``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing, suppress
from typing import cast

from sqlalchemy.orm import Session as DbSession
from starlette.requests import Request

from ..auth import SESSION_COOKIE, resolve_session_record
from ..config import Settings

logger = logging.getLogger(__name__)

SESSION_REVALIDATE_SECONDS: float = 30.0


def session_validator(
    request: Request,
    db: DbSession,
    settings: Settings,
) -> Callable[[], bool]:
    """Return a zero-argument session check bound to the open request.

    The check reads the ``hub_session`` cookie and returns ``False`` when it is
    absent. It expires the identity map first so a revocation or deactivation
    committed by another request is visible, then resolves the token without
    touching the timestamps. Any database error fails closed.
    """

    def is_valid() -> bool:
        token = request.cookies.get(SESSION_COOKIE)
        if not token:
            return False
        try:
            db.expire_all()
            return (
                resolve_session_record(
                    db,
                    token,
                    ttl_seconds=settings.session_ttl_seconds,
                    max_age_seconds=settings.session_max_age_seconds,
                    touch=False,
                )
                is not None
            )
        except Exception:
            logger.debug("session revalidation failed", exc_info=True)
            return False

    return is_valid


async def with_session_revalidation[T](
    frames: AsyncIterator[T],
    *,
    is_valid: Callable[[], bool],
    interval: float | None = None,
) -> AsyncIterator[T]:
    """Forward ``frames`` until ``is_valid()`` turns false, then close them.

    A single pending ``anext`` task is awaited with a persistent deadline, so
    both busy and idle streams are revalidated every ``interval`` seconds
    rather than ``wait_for`` restarting the timer on every frame. The upstream
    generator is always closed in ``finally``.
    """
    delay = SESSION_REVALIDATE_SECONDS if interval is None else interval
    loop = asyncio.get_running_loop()
    pending: asyncio.Task[T] | None = None
    async with aclosing(cast("AsyncGenerator[T, None]", frames)):
        try:
            deadline = loop.time() + delay
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    if not is_valid():
                        return
                    deadline = loop.time() + delay
                    remaining = deadline - loop.time()
                if pending is None:
                    pending = asyncio.ensure_future(anext(frames))
                done, _pending = await asyncio.wait({pending}, timeout=remaining)
                if pending not in done:
                    continue
                try:
                    item = pending.result()
                except StopAsyncIteration:
                    pending = None
                    return
                pending = None
                yield item
        finally:
            if pending is not None:
                pending.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await pending
