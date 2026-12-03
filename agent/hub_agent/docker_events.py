"""Docker container event stream (SPECS §5.4.4).

The module is read-only: it subscribes to the Docker ``container`` events
carrying the ``com.ddev.platform=ddev`` label, normalises them into
:class:`ContainerEvent` and forwards them to an async callback. No container is
ever started, stopped or inspected. The Docker SDK is imported lazily inside the
background thread so unit tests never load it: inject a fake
:class:`DockerEventSource` instead.

The watcher never lets an error escape: a broken stream is logged, the
reconnect delay is awaited (cancellable) and the stream is reopened.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Protocol

logger = logging.getLogger("hub_agent.docker_events")

LABEL_PLATFORM = "com.ddev.platform"
LABEL_SITE_NAME = "com.ddev.site-name"
LABEL_APPROOT = "com.ddev.approot"
LABEL_COMPOSE_SERVICE = "com.docker.compose.service"
PLATFORM_VALUE = "ddev"
DDEV_PLATFORM_FILTER = f"{LABEL_PLATFORM}={PLATFORM_VALUE}"
DOCKER_EVENT_FILTERS: dict[str, str] = {
    "type": "container",
    "label": DDEV_PLATFORM_FILTER,
}

ALLOWED_ACTIONS: frozenset[str] = frozenset({"start", "stop", "die", "destroy", "health_status"})


def _as_mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _as_optional_str(value: object) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _as_labels(value: object) -> Mapping[str, str]:
    labels = {
        key: item
        for key, item in _as_mapping(value).items()
        if isinstance(key, str) and isinstance(item, str)
    }
    return MappingProxyType(labels)


def _as_time_ns(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


@dataclass(frozen=True, slots=True)
class ContainerEvent:
    """A normalised DDEV container event."""

    action: str
    container_id: str = ""
    site_name: str | None = None
    approot: str | None = None
    service: str | None = None
    health: str | None = None
    time_ns: int | None = None
    labels: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))


def parse_docker_event(event: Mapping[str, object]) -> ContainerEvent | None:
    """Normalise one Docker event, returning ``None`` when it is not retained.

    Missing or malformed fields are tolerated: this function never raises.
    """
    try:
        return _parse_docker_event(event)
    except Exception:
        logger.debug("unparsable docker event ignored")
        return None


def _parse_docker_event(event: Mapping[str, object]) -> ContainerEvent | None:
    if not isinstance(event, Mapping):
        return None
    if event.get("Type") != "container":
        return None

    raw_action = event.get("Action")
    if not isinstance(raw_action, str):
        return None
    base, _, detail = raw_action.partition(":")
    action = base.strip().lower()
    if action not in ALLOWED_ACTIONS:
        return None

    health: str | None = None
    if action == "health_status":
        health = _as_optional_str(detail)
        if health is not None:
            health = health.lower()

    actor = _as_mapping(event.get("Actor"))
    labels = _as_labels(actor.get("Attributes"))
    if labels.get(LABEL_PLATFORM) != PLATFORM_VALUE:
        return None
    site_name = _as_optional_str(labels.get(LABEL_SITE_NAME))
    if site_name is None:
        return None

    return ContainerEvent(
        action=action,
        container_id=_as_str(actor.get("ID")) or _as_str(actor.get("Id")),
        site_name=site_name,
        approot=_as_optional_str(labels.get(LABEL_APPROOT)),
        service=_as_optional_str(labels.get(LABEL_COMPOSE_SERVICE)),
        health=health,
        time_ns=_as_time_ns(event.get("timeNano")),
        labels=labels,
    )


class DockerEventSource(Protocol):
    """Read-only source of raw Docker event mappings."""

    def events(self) -> AsyncIterator[Mapping[str, object]]: ...


class _End:
    """Queue marker meaning the background stream stopped."""

    __slots__ = ()


_END = _End()

EventCallback = Callable[[ContainerEvent], Awaitable[None]]


class _Resources:
    """Objects owned by the background thread, closed on cleanup."""

    __slots__ = ("client", "stream")

    def __init__(self) -> None:
        self.client: Any = None
        self.stream: Any = None


def _close_quietly(value: object | None) -> None:
    if value is None:
        return
    close = getattr(value, "close", None)
    if callable(close):
        with suppress(Exception):
            close()


class DockerSdkEventSource:
    """Stream Docker events from a daemon thread into an asyncio queue."""

    def __init__(self) -> None:
        self._stop = threading.Event()

    async def events(self) -> AsyncIterator[Mapping[str, object]]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Mapping[str, object] | _End] = asyncio.Queue()
        resources = _Resources()
        self._stop.clear()
        thread = threading.Thread(
            target=self._run,
            args=(loop, queue, resources),
            name="hub-docker-events",
            daemon=True,
        )
        thread.start()
        try:
            while True:
                item = await queue.get()
                if isinstance(item, _End):
                    return
                yield item
        finally:
            self._stop.set()
            _close_quietly(resources.stream)
            _close_quietly(resources.client)
            with suppress(Exception):
                await asyncio.to_thread(thread.join, 2.0)

    def _run(
        self,
        loop: asyncio.AbstractEventLoop,
        queue: asyncio.Queue[Mapping[str, object] | _End],
        resources: _Resources,
    ) -> None:
        try:
            import docker
        except Exception as exc:
            logger.warning("docker SDK unavailable for events (%s)", type(exc).__name__)
            self._signal_end(loop, queue)
            return

        try:
            resources.client = docker.from_env()
        except Exception as exc:
            logger.warning("docker client unavailable for events (%s)", type(exc).__name__)
            self._signal_end(loop, queue)
            return

        try:
            resources.stream = resources.client.events(
                decode=True,
                filters=dict(DOCKER_EVENT_FILTERS),
            )
            for event in resources.stream:
                if self._stop.is_set():
                    break
                if isinstance(event, Mapping):
                    loop.call_soon_threadsafe(queue.put_nowait, event)
        except Exception as exc:
            if not self._stop.is_set():
                logger.warning("docker event stream ended (%s)", type(exc).__name__)
        finally:
            _close_quietly(resources.stream)
            _close_quietly(resources.client)
            self._signal_end(loop, queue)

    @staticmethod
    def _signal_end(
        loop: asyncio.AbstractEventLoop,
        queue: asyncio.Queue[Mapping[str, object] | _End],
    ) -> None:
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(queue.put_nowait, _END)


class DockerEventWatcher:
    """Consume a :class:`DockerEventSource`, parse events and call back."""

    def __init__(
        self,
        source: DockerEventSource,
        on_event: EventCallback,
        reconnect_delay: float = 2.0,
    ) -> None:
        self._source = source
        self._on_event = on_event
        self._reconnect_delay = reconnect_delay
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Start the watcher task if it is not already running."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name="hub-docker-events")

    def stop(self) -> None:
        """Request a stop; await :meth:`wait_closed` for full cleanup."""
        self._stop_event.set()
        task = self._task
        if task is not None and not task.done():
            task.cancel()

    async def wait_closed(self) -> None:
        """Wait for the watcher task to finish, suppressing cancellation."""
        task = self._task
        self._task = None
        if task is None:
            return
        with suppress(asyncio.CancelledError):
            await task

    async def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                async for raw in self._source.events():
                    if self._stop_event.is_set():
                        return
                    await self._dispatch(raw)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._stop_event.is_set():
                    return
                logger.warning(
                    "docker event stream failed (%s); reconnecting in %ss",
                    type(exc).__name__,
                    self._reconnect_delay,
                )
            else:
                if self._stop_event.is_set():
                    return
                logger.info(
                    "docker event stream ended; reconnecting in %ss",
                    self._reconnect_delay,
                )
            if await self._sleep_or_stop(self._reconnect_delay):
                return

    async def _dispatch(self, raw: Mapping[str, object]) -> None:
        event = parse_docker_event(raw)
        if event is None:
            return
        try:
            await self._on_event(event)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("docker event callback failed")

    async def _sleep_or_stop(self, seconds: float) -> bool:
        with suppress(TimeoutError):
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)
        return self._stop_event.is_set()
