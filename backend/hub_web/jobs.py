"""Persistent job queue and worker pool for the DDEV Hub web API.

The queue lives in the ``jobs`` table; a small in-process pool of
``HUB_JOB_CONCURRENCY`` workers drains it. Every job runs through the agent
client (never through a shell or Docker) and its output is written to
``data/jobs/<id>.log`` while the same lines are fanned out to log
subscribers.

Invariants:

* at most one job per project is ``queued`` or ``running`` (checked when a
  job is created and again when a worker claims it);
* jobs that were ``running`` when the API stopped are marked ``failed`` with
  ``error="interrupted"`` on the next start (SPECS §7.3);
* stopping the service cancels the workers but leaves running rows untouched,
  so the next start recovers them;
* cancelling a running job only sets its event: the worker closes the agent
  stream, which makes the agent terminate ``ddev``.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol, TextIO
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .agent_client import AgentError, AgentProtocolError, AgentUnavailable
from .config import Settings
from .errors import CONFLICT, NOT_FOUND, VALIDATION_ERROR, ApiError
from .models import Job

logger = logging.getLogger(__name__)

_ACTIONS = frozenset({"start", "stop", "restart"})
_BROKER_QUEUE_SIZE = 256
_REQUEUE_DELAY_SECONDS = 0.05
_NOTIFICATION_KEYS = {
    "success": "job.success",
    "failed": "job.failed",
    "cancelled": "job.cancelled",
}

Clock = Callable[[], datetime]
JobEvent = dict[str, object]
ClaimResult = Literal["claimed", "requeue", "skip"]


class AgentActionSource(Protocol):
    """The subset of :class:`~hub_web.agent_client.AgentClient` used here."""

    def stream_action(self, name: str, action: str) -> AsyncIterator[dict[str, object]]:
        """Yield one project action as NDJSON events."""
        ...


class LiveStatePublisher(Protocol):
    """The subset of :class:`~hub_web.state.LiveState` used here."""

    def publish_internal(self, event: dict[str, object]) -> None:
        """Fan one web-originated event out to SSE subscribers."""
        ...


class LogSubscription(Protocol):
    """A live log iterator that can be closed deterministically."""

    def __aiter__(self) -> AsyncIterator[str]:
        """Return the iterator itself."""
        ...

    async def __anext__(self) -> str:
        """Return the next log line or raise ``StopAsyncIteration``."""
        ...

    async def aclose(self) -> None:
        """Stop receiving lines and detach from the broker."""
        ...


class ProjectBusy(ApiError):
    """Another job is already active for this project (HTTP 409)."""

    def __init__(self, project: str) -> None:
        super().__init__(409, CONFLICT, "project busy", {"project": project})


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _isoformat(value: datetime | None) -> str | None:
    """Serialise a datetime as an ISO-8601 UTC string."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _relative_log_path(log_path: str | None, data_dir: Path | None) -> str | None:
    """Return ``log_path`` relative to ``data_dir`` when possible.

    Job payloads never leak an absolute container path: the route exposes
    ``jobs/<id>.log`` while the database keeps the same value the worker uses.
    """
    if log_path is None:
        return None
    if data_dir is None:
        return log_path
    path = Path(log_path)
    try:
        return path.relative_to(data_dir).as_posix()
    except ValueError:
        return log_path


def job_to_dict(job: Job, *, data_dir: Path | None = None) -> JobEvent:
    """Serialise one job for the API and SSE payloads (dates in ISO UTC)."""
    return {
        "id": job.id,
        "type": job.type,
        "project": job.project,
        "status": job.status,
        "user_id": job.user_id,
        "created_at": _isoformat(job.created_at),
        "started_at": _isoformat(job.started_at),
        "finished_at": _isoformat(job.finished_at),
        "exit_code": job.exit_code,
        "log_path": _relative_log_path(job.log_path, data_dir),
        "error": job.error,
    }


class _BrokerSubscription:
    """One live log subscription, registered as soon as it is created.

    An async generator would only register on its first ``__anext__`` call,
    which lets the route replay the persisted file before it is subscribed and
    lose lines produced in between. This iterator registers eagerly and removes
    itself exactly once on completion or :meth:`aclose`.
    """

    def __init__(self, broker: JobLogBroker, job_id: str) -> None:
        self._broker = broker
        self._job_id = job_id
        self._queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=broker.queue_size)
        self._detached = False
        broker.add_subscriber(job_id, self._queue)

    def __aiter__(self) -> _BrokerSubscription:
        return self

    async def __anext__(self) -> str:
        item = await self._queue.get()
        if item is None:
            self._detach()
            raise StopAsyncIteration
        return item

    async def aclose(self) -> None:
        """Stop receiving lines and detach from the broker."""
        self._detach()

    def _detach(self) -> None:
        if self._detached:
            return
        self._detached = True
        self._broker.remove_subscriber(self._job_id, self._queue)


class JobLogBroker:
    """Fan job log lines out to every live subscriber, never blocking.

    A subscriber that falls behind loses its oldest buffered line instead of
    slowing the worker. ``close`` sends a ``None`` sentinel so every
    subscription ends cleanly; subscribers are always removed on close or
    ``aclose``.
    """

    def __init__(self, queue_size: int = _BROKER_QUEUE_SIZE) -> None:
        self.queue_size = queue_size
        self._subscribers: dict[str, set[asyncio.Queue[str | None]]] = {}

    def add_subscriber(self, job_id: str, queue: asyncio.Queue[str | None]) -> None:
        """Register ``queue`` before any log line is read or replayed."""
        self._subscribers.setdefault(job_id, set()).add(queue)

    def remove_subscriber(self, job_id: str, queue: asyncio.Queue[str | None]) -> None:
        """Detach ``queue`` and drop the empty job bucket."""
        subscribers = self._subscribers.get(job_id)
        if subscribers is None:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(job_id, None)

    def publish(self, job_id: str, line: str) -> None:
        """Queue one log line for all subscribers of ``job_id``."""
        subscribers = self._subscribers.get(job_id)
        if not subscribers:
            return
        for queue in tuple(subscribers):
            try:
                queue.put_nowait(line)
            except asyncio.QueueFull:
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
                with suppress(asyncio.QueueFull):
                    queue.put_nowait(line)

    def subscribe(self, job_id: str) -> LogSubscription:
        """Return an eagerly registered iterator of log lines for ``job_id``."""
        return _BrokerSubscription(self, job_id)

    def close(self, job_id: str) -> None:
        """End every subscription for ``job_id``."""
        subscribers = self._subscribers.pop(job_id, None)
        if not subscribers:
            return
        for queue in subscribers:
            try:
                queue.put_nowait(None)
            except asyncio.QueueFull:
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
                with suppress(asyncio.QueueFull):
                    queue.put_nowait(None)

    def close_all(self) -> None:
        """End every subscription (used when the service stops)."""
        for job_id in list(self._subscribers):
            self.close(job_id)


class JobService:
    """Persistent job queue with a bounded pool of async workers."""

    def __init__(
        self,
        settings: Settings,
        agent_client: AgentActionSource,
        live_state: LiveStatePublisher | None,
        session_factory: sessionmaker[Session],
        broker: JobLogBroker | None = None,
        concurrency: int | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._settings = settings
        self._agent_client = agent_client
        self._live_state = live_state
        self._session_factory = session_factory
        self._broker = broker if broker is not None else JobLogBroker()
        requested = concurrency if concurrency is not None else settings.job_concurrency
        self._concurrency = max(1, requested)
        self._clock = clock if clock is not None else _utcnow
        self._lock = asyncio.Lock()
        self._queue: asyncio.Queue[str] | None = None
        self._workers: list[asyncio.Task[None]] = []
        self._cancel_events: dict[str, asyncio.Event] = {}

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        """Create the log directory, recover interrupted jobs and start workers.

        Recovery marks every ``running`` job as ``failed`` / ``interrupted``,
        then every still-queued job is enqueued. The call returns immediately:
        the workers run as background tasks.
        """
        self._settings.jobs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self._workers:
            return
        with self._session_factory() as session:
            self._recover(session)
            queued = session.scalars(
                select(Job).where(Job.status == "queued").order_by(Job.created_at, Job.id)
            ).all()
            queued_ids = [job.id for job in queued]
        self._queue = asyncio.Queue()
        for job_id in queued_ids:
            self._queue.put_nowait(job_id)
        self._workers = [
            asyncio.create_task(self._worker(), name=f"hub-job-worker-{index}")
            for index in range(self._concurrency)
        ]

    async def stop(self) -> None:
        """Cancel the workers and close the broker.

        Running jobs are deliberately left ``running``: if the process really
        stops, the next :meth:`start` turns them into ``failed``/``interrupted``.
        """
        workers = self._workers
        self._workers = []
        for worker in workers:
            worker.cancel()
        for worker in workers:
            with suppress(asyncio.CancelledError):
                await worker
        self._queue = None
        self._broker.close_all()
        self._cancel_events.clear()

    def _recover(self, session: Session) -> None:
        """Mark jobs left running by a previous process as interrupted."""
        now = self._clock()
        running = session.scalars(select(Job).where(Job.status == "running")).all()
        for job in running:
            job.status = "failed"
            job.error = "interrupted"
            job.finished_at = now
        session.commit()

    # -- queue API ---------------------------------------------------------

    async def create_job(self, project: str, action: str, user_id: int | None) -> Job:
        """Validate, persist and enqueue one job.

        Raises :class:`ProjectBusy` (HTTP 409) when the project already has a
        queued or running job and ``web.validation_error`` for an unknown
        action.
        """
        if action not in _ACTIONS:
            raise ApiError(422, VALIDATION_ERROR, "invalid action", {"action": action})
        job_id = str(uuid4())
        log_path = self._settings.jobs_dir / f"{job_id}.log"
        async with self._lock:
            with self._session_factory() as session:
                busy = session.scalar(
                    select(Job.id)
                    .where(Job.project == project, Job.status.in_(("queued", "running")))
                    .limit(1)
                )
                if busy is not None:
                    raise ProjectBusy(project)
                job = Job(
                    id=job_id,
                    project=project,
                    type=action,
                    status="queued",
                    user_id=user_id,
                    created_at=self._clock(),
                    log_path=str(log_path),
                )
                session.add(job)
                session.commit()
                session.refresh(job)
                payload = job_to_dict(job, data_dir=self._settings.data_dir)
                session.expunge(job)
        self._publish_job(payload)
        if self._queue is not None:
            self._queue.put_nowait(job_id)
        return job

    async def cancel_job(self, job_id: str, *, user_id: int | None = None) -> Job:
        """Cancel a queued job or signal a running worker to stop it.

        ``user_id`` is accepted for the route layer (audit) and is not stored
        here. A finished job raises ``web.conflict``; an unknown id raises
        ``web.not_found``.
        """
        del user_id
        payload: JobEvent | None = None
        async with self._lock:
            with self._session_factory() as session:
                job = session.get(Job, job_id)
                if job is None:
                    raise ApiError(404, NOT_FOUND, "job not found", {"job_id": job_id})
                if job.status == "queued":
                    job.status = "cancelled"
                    job.finished_at = self._clock()
                    session.commit()
                    session.refresh(job)
                    payload = job_to_dict(job, data_dir=self._settings.data_dir)
                elif job.status == "running":
                    event = self._cancel_events.get(job_id)
                    if event is not None:
                        event.set()
                    else:
                        job.status = "cancelled"
                        job.finished_at = self._clock()
                        session.commit()
                        session.refresh(job)
                        payload = job_to_dict(job, data_dir=self._settings.data_dir)
                else:
                    raise ApiError(409, CONFLICT, "job already finished", {"job_id": job_id})
                session.expunge(job)
        if payload is not None:
            self._publish_job(payload)
            self._notify("job.cancelled", str(payload["project"]), job_id)
        return job

    def get_job(self, job_id: str) -> Job | None:
        """Return one job, or ``None`` when the id is unknown."""
        with self._session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                return None
            session.expunge(job)
            return job

    def list_jobs(self, status: str | None = None, project: str | None = None) -> list[Job]:
        """Return jobs filtered by status and/or project, newest first."""
        statement = select(Job)
        if status is not None:
            statement = statement.where(Job.status == status)
        if project is not None:
            statement = statement.where(Job.project == project)
        statement = statement.order_by(Job.created_at.desc(), Job.id.desc())
        with self._session_factory() as session:
            jobs = list(session.scalars(statement).all())
            session.expunge_all()
            return jobs

    def read_log(self, job_id: str) -> str:
        """Return the persisted log file, or an empty string when absent."""
        job = self.get_job(job_id)
        if job is None or job.log_path is None:
            return ""
        path = Path(job.log_path)
        if not path.is_absolute():
            path = self._settings.jobs_dir / path
        try:
            return path.read_text(encoding="utf-8")
        except OSError:
            return ""

    def subscribe_logs(self, job_id: str) -> LogSubscription:
        """Return the live log subscription for ``job_id``.

        The route layer (4.1b) replays the file through :meth:`read_log`
        before forwarding this live iterator.
        """
        return self._broker.subscribe(job_id)

    # -- workers -----------------------------------------------------------

    async def _worker(self) -> None:
        queue = self._queue
        if queue is None:
            return
        while True:
            job_id = await queue.get()
            try:
                outcome = await self._claim(job_id)
                if outcome == "requeue":
                    await asyncio.sleep(_REQUEUE_DELAY_SECONDS)
                    queue.put_nowait(job_id)
                    continue
                if outcome == "skip":
                    continue
                await self._run_job(job_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("job worker failed")
            finally:
                queue.task_done()

    async def _claim(self, job_id: str) -> ClaimResult:
        """Atomically move a queued job to running, in one pass per project."""
        payload: JobEvent
        async with self._lock:
            with self._session_factory() as session:
                job = session.get(Job, job_id)
                if job is None or job.status != "queued":
                    return "skip"
                busy = session.scalar(
                    select(Job.id)
                    .where(Job.project == job.project, Job.status == "running")
                    .limit(1)
                )
                if busy is not None:
                    return "requeue"
                job.status = "running"
                job.started_at = self._clock()
                session.commit()
                session.refresh(job)
                payload = job_to_dict(job, data_dir=self._settings.data_dir)
                self._cancel_events[job_id] = asyncio.Event()
        self._publish_job(payload)
        return "claimed"

    async def _run_job(self, job_id: str) -> None:
        with self._session_factory() as session:
            job = session.get(Job, job_id)
            if job is None or job.log_path is None:
                return
            project = job.project
            action = job.type
            log_path = Path(job.log_path)

        log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        cancel_event = self._cancel_events.setdefault(job_id, asyncio.Event())
        status: str | None = None
        exit_code: int | None = None
        error: str | None = None
        consumer: asyncio.Task[int] | None = None
        cancel_wait: asyncio.Task[bool] | None = None
        try:
            fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                handle = open(fd, "w", encoding="utf-8")  # noqa: SIM115 - closed below
            except BaseException:
                os.close(fd)
                raise
            with handle:
                consumer = asyncio.create_task(self._consume(job_id, project, action, handle))
                cancel_wait = asyncio.create_task(cancel_event.wait())
                await asyncio.wait(
                    {consumer, cancel_wait},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if cancel_event.is_set():
                    consumer.cancel()
                    with suppress(asyncio.CancelledError):
                        await consumer
                    status = "cancelled"
                else:
                    cancel_wait.cancel()
                    with suppress(asyncio.CancelledError):
                        await cancel_wait
                    cancel_wait = None
                    failure = consumer.exception()
                    if failure is None:
                        exit_code = consumer.result()
                        status = "success" if exit_code == 0 else "failed"
                    else:
                        status = "failed"
                        error = _error_code(failure)
                        logger.warning("job %s failed: %s", job_id, type(failure).__name__)
        finally:
            for task in (consumer, cancel_wait):
                if task is not None and not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
            self._cancel_events.pop(job_id, None)
            self._broker.close(job_id)
        if status is not None:
            self._finish(job_id, status, exit_code, error)

    async def _consume(
        self,
        job_id: str,
        project: str,
        action: str,
        handle: TextIO,
    ) -> int:
        """Write agent lines to the log file and publish them to subscribers."""
        exit_code = 0
        async for event in self._agent_client.stream_action(project, action):
            event_type = event.get("type")
            if event_type == "line":
                raw_line = event.get("line")
                line = raw_line if isinstance(raw_line, str) else ""
                handle.write(f"{line}\n")
                handle.flush()
                self._broker.publish(job_id, line)
            elif event_type == "exit":
                exit_code = _coerce_exit_code(event.get("code"))
                break
        return exit_code

    def _finish(
        self,
        job_id: str,
        status: str,
        exit_code: int | None,
        error: str | None,
    ) -> None:
        payload: JobEvent
        project: str
        with self._session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                return
            job.status = status
            job.exit_code = exit_code
            job.finished_at = self._clock()
            if error is not None:
                job.error = error
            session.commit()
            session.refresh(job)
            payload = job_to_dict(job, data_dir=self._settings.data_dir)
            project = job.project
        self._publish_job(payload)
        self._notify(_NOTIFICATION_KEYS[status], project, job_id)

    # -- event publication -------------------------------------------------

    def _publish_job(self, payload: JobEvent) -> None:
        if self._live_state is None:
            return
        self._live_state.publish_internal({"type": "job.updated", "job": payload})

    def _notify(self, key: str, project: str, job_id: str) -> None:
        if self._live_state is None:
            return
        self._live_state.publish_internal(
            {
                "type": "notification",
                "key": key,
                "params": {"project": project, "job_id": job_id},
            }
        )


def _coerce_exit_code(value: object) -> int:
    """Read an agent ``exit`` code without letting bad input crash a worker."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


def _error_code(exc: BaseException) -> str:
    """Map an agent failure to the stable code exposed by the job row."""
    if isinstance(exc, AgentUnavailable):
        return "agent.unavailable"
    if isinstance(exc, AgentError):
        return exc.code or "agent.error"
    if isinstance(exc, AgentProtocolError):
        return "agent.protocol"
    return "agent.error"
