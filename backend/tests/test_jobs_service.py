"""Tests for the persistent job queue and worker pool.

Every test uses a temporary SQLite database, a fake agent client and a fake
live state: no Docker, no ddev and no Unix socket is touched.
"""

from __future__ import annotations

import asyncio
import stat
from collections.abc import AsyncIterator, Callable, Iterator
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from hub_web.agent_client import AgentError, AgentProtocolError, AgentUnavailable
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings
from hub_web.jobs import JobService, ProjectBusy
from hub_web.models import Job, User

Payload = dict[str, object]


class FakeAgent:
    """Deterministic stand-in for :class:`~hub_web.agent_client.AgentClient`."""

    def __init__(
        self,
        *,
        lines: list[str] | None = None,
        exit_code: int = 0,
        error: BaseException | None = None,
        gate: asyncio.Event | None = None,
        delay: float = 0.0,
    ) -> None:
        self.lines = list(lines or [])
        self.exit_code = exit_code
        self.error = error
        self.gate = gate
        self.delay = delay
        self.calls: list[tuple[str, str]] = []
        self.active = 0
        self.peak = 0
        self.project_active: dict[str, int] = {}
        self.project_peak: dict[str, int] = {}
        self.started = 0
        self.cancelled = 0
        self.started_event = asyncio.Event()
        self.reached_gate = asyncio.Event()

    def stream_action(self, name: str, action: str) -> AsyncIterator[Payload]:
        return self._stream(name, action)

    async def _stream(self, name: str, action: str) -> AsyncIterator[Payload]:
        self.calls.append((name, action))
        self.active += 1
        self.peak = max(self.peak, self.active)
        current = self.project_active.get(name, 0) + 1
        self.project_active[name] = current
        self.project_peak[name] = max(self.project_peak.get(name, 0), current)
        self.started += 1
        self.started_event.set()
        try:
            if self.error is not None:
                raise self.error
            if self.delay:
                await asyncio.sleep(self.delay)
            for line in self.lines:
                yield {"type": "line", "stream": "stdout", "line": line}
            if self.gate is not None:
                self.reached_gate.set()
                await self.gate.wait()
            yield {"type": "exit", "code": self.exit_code}
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        finally:
            self.active -= 1
            self.project_active[name] = self.project_active.get(name, 1) - 1


class FakeLiveState:
    """Record every event published by the job service."""

    def __init__(self) -> None:
        self.events: list[Payload] = []

    def publish_internal(self, event: Payload) -> None:
        self.events.append(deepcopy(event))


@dataclass
class Env:
    settings: Settings
    factory: sessionmaker[Session]
    engine: Engine
    user_id: int


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[Env]:
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        job_concurrency=2,
    )
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as session:
        user = User(
            email="admin@example.com",
            name="Admin",
            password_hash="$argon2id$dummy",
            role="admin",
        )
        session.add(user)
        session.commit()
        user_id = user.id
    try:
        yield Env(settings=settings, factory=factory, engine=engine, user_id=user_id)
    finally:
        engine.dispose()


def _service(
    env: Env,
    agent: FakeAgent,
    live_state: FakeLiveState,
    *,
    concurrency: int | None = None,
) -> JobService:
    return JobService(
        env.settings,
        agent,
        live_state,
        env.factory,
        concurrency=concurrency,
    )


async def _wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


def _status(env: Env, job_id: str) -> str | None:
    with env.factory() as session:
        job = session.get(Job, job_id)
        return None if job is None else job.status


def _stored_job(env: Env, job_id: str) -> Job:
    with env.factory() as session:
        job = session.get(Job, job_id)
        assert job is not None
        session.expunge(job)
        return job


def _insert_job(
    env: Env,
    *,
    project: str,
    status: str,
    type_: str = "start",
    started: bool = False,
) -> str:
    job_id = str(uuid4())
    now = datetime.now(UTC)
    with env.factory() as session:
        session.add(
            Job(
                id=job_id,
                project=project,
                type=type_,
                status=status,
                created_at=now,
                started_at=now if started else None,
                log_path=str(env.settings.jobs_dir / f"{job_id}.log"),
            )
        )
        session.commit()
    return job_id


def _events(state: FakeLiveState, event_type: str) -> list[Payload]:
    return [event for event in state.events if event.get("type") == event_type]


def _job_payloads(state: FakeLiveState) -> list[Payload]:
    return [cast("Payload", event["job"]) for event in _events(state, "job.updated")]


def _notifications(state: FakeLiveState) -> list[Payload]:
    return _events(state, "notification")


async def test_create_job_persists_queued_row_and_publishes_event(env: Env) -> None:
    state = FakeLiveState()
    service = _service(env, FakeAgent(), state)
    try:
        job = await service.create_job("alpha", "start", env.user_id)

        assert job.status == "queued"
        assert job.type == "start"
        assert job.log_path == str(env.settings.jobs_dir / f"{job.id}.log")

        events = _events(state, "job.updated")
        assert len(events) == 1
        payload = cast("Payload", events[0]["job"])
        assert payload["status"] == "queued"
        assert payload["type"] == "start"
        assert payload["log_path"] == f"jobs/{job.id}.log"
    finally:
        await service.stop()


async def test_second_job_same_project_is_busy_and_other_projects_allowed(env: Env) -> None:
    state = FakeLiveState()
    service = _service(env, FakeAgent(), state)
    try:
        await service.create_job("alpha", "start", env.user_id)

        with pytest.raises(ProjectBusy) as excinfo:
            await service.create_job("alpha", "restart", env.user_id)
        assert excinfo.value.status_code == 409

        other = await service.create_job("beta", "start", 1)
        assert other.project == "beta"
    finally:
        await service.stop()


async def test_running_job_writes_log_broker_and_success(env: Env) -> None:
    state = FakeLiveState()
    agent = FakeAgent(lines=["line one", "line two"], exit_code=0)
    service = _service(env, agent, state)
    job = await service.create_job("alpha", "restart", env.user_id)
    received: list[str] = []

    async def collect() -> None:
        async for line in service.subscribe_logs(job.id):
            received.append(line)

    collector = asyncio.create_task(collect())
    try:
        await service.start()
        await _wait_until(lambda: _status(env, job.id) == "success")
        await asyncio.wait_for(collector, 1.0)

        log_file = env.settings.jobs_dir / f"{job.id}.log"
        assert log_file.read_text(encoding="utf-8") == "line one\nline two\n"
        assert received == ["line one", "line two"]
        assert agent.calls == [("alpha", "restart")]

        stored = _stored_job(env, job.id)
        assert stored.exit_code == 0
        assert stored.finished_at is not None
        assert stored.error is None

        statuses = [payload["status"] for payload in _job_payloads(state)]
        assert statuses == ["queued", "running", "success"]
        notifications = _notifications(state)
        assert notifications[-1]["key"] == "job.success"
        assert notifications[-1]["params"] == {"project": "alpha", "job_id": job.id}
    finally:
        await service.stop()


async def test_job_log_and_jobs_dir_have_restrictive_modes(env: Env) -> None:
    """The jobs directory is 0700 and each job log is 0600 (no world access)."""
    state = FakeLiveState()
    service = _service(env, FakeAgent(lines=["ok"]), state)
    jobs_dir = env.settings.jobs_dir
    assert not jobs_dir.exists()
    try:
        job = await service.create_job("alpha", "start", env.user_id)
        await service.start()
        await _wait_until(lambda: _status(env, job.id) == "success")

        log_file = jobs_dir / f"{job.id}.log"
        assert stat.S_IMODE(jobs_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(log_file.stat().st_mode) == 0o600
    finally:
        await service.stop()


async def test_non_zero_exit_marks_job_failed(env: Env) -> None:
    state = FakeLiveState()
    service = _service(env, FakeAgent(exit_code=3), state)
    try:
        job = await service.create_job("alpha", "stop", None)
        await service.start()
        await _wait_until(lambda: _status(env, job.id) == "failed")

        stored = _stored_job(env, job.id)
        assert stored.exit_code == 3
        assert _notifications(state)[-1]["key"] == "job.failed"
    finally:
        await service.stop()


@pytest.mark.parametrize(
    ("error", "expected_code"),
    [
        (AgentUnavailable("down"), "agent.unavailable"),
        (AgentError(502, "agent.action_failed", "failed"), "agent.action_failed"),
        (AgentProtocolError("bad line"), "agent.protocol"),
    ],
)
async def test_agent_failure_marks_job_failed_with_stable_code(
    env: Env,
    error: BaseException,
    expected_code: str,
) -> None:
    state = FakeLiveState()
    service = _service(env, FakeAgent(error=error), state)
    try:
        job = await service.create_job("alpha", "start", None)
        await service.start()
        await _wait_until(lambda: _status(env, job.id) == "failed")

        stored = _stored_job(env, job.id)
        assert stored.error == expected_code
        assert stored.exit_code is None
        assert _notifications(state)[-1]["key"] == "job.failed"
    finally:
        await service.stop()


async def test_concurrency_is_bounded_by_setting(env: Env) -> None:
    gate = asyncio.Event()
    agent = FakeAgent(lines=["x"], gate=gate)
    service = _service(env, agent, FakeLiveState(), concurrency=2)
    try:
        jobs = [await service.create_job(f"project-{index}", "start", None) for index in range(4)]
        await service.start()
        await _wait_until(lambda: agent.started >= 2)

        assert agent.peak == 2
        gate.set()
        await _wait_until(lambda: all(_status(env, job.id) == "success" for job in jobs))
        assert agent.peak <= 2
    finally:
        await service.stop()


async def test_cancel_queued_job_never_runs(env: Env) -> None:
    state = FakeLiveState()
    agent = FakeAgent()
    service = _service(env, agent, state)
    try:
        job = await service.create_job("alpha", "start", env.user_id)

        cancelled = await service.cancel_job(job.id, user_id=env.user_id)

        assert cancelled.status == "cancelled"
        assert agent.calls == []
        assert _stored_job(env, job.id).finished_at is not None
        assert _notifications(state)[-1]["key"] == "job.cancelled"
    finally:
        await service.stop()


async def test_cancel_running_job_stops_agent_stream(env: Env) -> None:
    gate = asyncio.Event()
    state = FakeLiveState()
    agent = FakeAgent(lines=["booting"], gate=gate)
    service = _service(env, agent, state)
    try:
        job = await service.create_job("alpha", "start", env.user_id)
        await service.start()
        await _wait_until(agent.reached_gate.is_set)

        await service.cancel_job(job.id, user_id=env.user_id)
        await _wait_until(lambda: _status(env, job.id) == "cancelled")

        assert agent.cancelled == 1
        assert service.read_log(job.id) == "booting\n"
        assert _notifications(state)[-1]["key"] == "job.cancelled"
    finally:
        await service.stop()


async def test_start_recovers_running_job_and_runs_queued_job(env: Env) -> None:
    interrupted_id = _insert_job(env, project="legacy", status="running", started=True)
    queued_id = _insert_job(env, project="fresh", status="queued")
    state = FakeLiveState()
    service = _service(env, FakeAgent(lines=["ok"]), state)
    try:
        await service.start()
        await _wait_until(lambda: _status(env, queued_id) == "success")

        interrupted = _stored_job(env, interrupted_id)
        assert interrupted.status == "failed"
        assert interrupted.error == "interrupted"
        assert interrupted.finished_at is not None
        assert _status(env, queued_id) == "success"
    finally:
        await service.stop()


async def test_recovery_keeps_one_job_per_project(env: Env) -> None:
    first = _insert_job(env, project="same", status="queued")
    second = _insert_job(env, project="same", status="queued")
    agent = FakeAgent(lines=["x"], delay=0.01)
    service = _service(env, agent, FakeLiveState())
    try:
        await service.start()
        await _wait_until(
            lambda: _status(env, first) == "success" and _status(env, second) == "success"
        )

        assert agent.project_peak["same"] == 1
    finally:
        await service.stop()
