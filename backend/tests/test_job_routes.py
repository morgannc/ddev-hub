"""Tests for the job, action and job-log routes.

Every test uses a temporary SQLite database, a fake ``JobService`` and a fake
``LiveState``: no Docker, no ddev, no Unix socket and no real project action is
ever touched. Authentication goes through the real login route so cookies and
CSRF exercise the production path.

The job service fake returns real ORM ``Job`` objects so serialisation and
ordering match production; only the agent call is replaced by in-memory state.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from hub_web.auth import CSRF_COOKIE, CSRF_HEADER, hash_password, revoke_user_sessions
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings, get_db
from hub_web.errors import CONFLICT, NOT_FOUND, ApiError
from hub_web.jobs import JobService, ProjectBusy
from hub_web.main import create_app
from hub_web.models import AuditEntry, Job, User
from hub_web.routes import stream as stream_module
from hub_web.routes.jobs import job_log_frames
from hub_web.state import LiveState

PASSWORD = "correct horse battery"
VISIBLE = {"alpha", "beta", "gamma"}


class FakeLiveState:
    """Expose only the names in ``visible``; hidden names read as ``None``."""

    def __init__(self, visible: set[str]) -> None:
        self.visible = set(visible)

    def get_project(self, name: str) -> dict[str, object] | None:
        if name in self.visible:
            return {"name": name}
        return None


class FakeSubscription:
    """Eagerly registered live log iterator with a fake broker queue."""

    def __init__(self, service: FakeJobService, job_id: str) -> None:
        self._service = service
        self._queue = service.queue(job_id)
        self.closed = False
        service.calls.append(("subscribe", job_id))
        service.subscriptions.append(self)

    def __aiter__(self) -> FakeSubscription:
        return self

    async def __anext__(self) -> str:
        if self._service.paced_lines is not None:
            remaining = self._service.paced_lines
            if remaining <= 0:
                raise StopAsyncIteration
            self._service.paced_lines = remaining - 1
            await asyncio.sleep(self._service.paced_delay)
            return f"paced line {remaining}"
        item = await self._queue.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def aclose(self) -> None:
        if not self.closed:
            self.closed = True
            self._service.closed_subscriptions += 1


class FakeJobService:
    """In-memory stand-in for :class:`~hub_web.jobs.JobService`."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.jobs: dict[str, Job] = {}
        self.logs: dict[str, str] = {}
        self.live: dict[str, asyncio.Queue[str | None]] = {}
        self.calls: list[tuple[str, str]] = []
        self.subscriptions: list[FakeSubscription] = []
        self.closed_subscriptions = 0
        self.paced_lines: int | None = None
        self.paced_delay = 0.01

    def seed_job(
        self,
        project: str,
        *,
        status: str = "queued",
        action: str = "start",
        created_at: datetime | None = None,
        log: str = "",
        exit_code: int | None = None,
        user_id: int | None = None,
    ) -> Job:
        now = created_at or datetime.now(UTC)
        job_id = str(uuid4())
        job = Job(
            id=job_id,
            project=project,
            type=action,
            status=status,
            user_id=user_id,
            created_at=now,
            started_at=now + timedelta(seconds=1)
            if status in {"running", "success", "failed", "cancelled"}
            else None,
            finished_at=now + timedelta(seconds=2)
            if status in {"success", "failed", "cancelled"}
            else None,
            exit_code=exit_code,
            log_path=str(self.settings.jobs_dir / f"{job_id}.log"),
        )
        self.jobs[job_id] = job
        self.logs[job_id] = log
        return job

    async def create_job(self, project: str, action: str, user_id: int | None) -> Job:
        if any(
            job.project == project and job.status in {"queued", "running"}
            for job in self.jobs.values()
        ):
            raise ProjectBusy(project)
        return self.seed_job(project, status="queued", action=action, user_id=user_id)

    def get_job(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def list_jobs(self, status: str | None = None, project: str | None = None) -> list[Job]:
        jobs = [
            job
            for job in self.jobs.values()
            if (status is None or job.status == status)
            and (project is None or job.project == project)
        ]
        return sorted(jobs, key=lambda job: (job.created_at, job.id), reverse=True)

    async def cancel_job(self, job_id: str, *, user_id: int | None = None) -> Job:
        del user_id
        job = self.jobs.get(job_id)
        if job is None:
            raise ApiError(404, NOT_FOUND, "job not found", {"job_id": job_id})
        if job.status in {"success", "failed", "cancelled"}:
            raise ApiError(409, CONFLICT, "job already finished", {"job_id": job_id})
        job.status = "cancelled"
        job.finished_at = datetime.now(UTC)
        return job

    def read_log(self, job_id: str) -> str:
        self.calls.append(("read", job_id))
        return self.logs.get(job_id, "")

    def queue(self, job_id: str) -> asyncio.Queue[str | None]:
        return self.live.setdefault(job_id, asyncio.Queue())

    def subscribe_logs(self, job_id: str) -> FakeSubscription:
        return FakeSubscription(self, job_id)


@dataclass
class Env:
    app: FastAPI
    client: TestClient
    factory: sessionmaker[Session]
    settings: Settings
    service: FakeJobService
    state: FakeLiveState


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[Env]:
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        session_ttl_seconds=3600,
        public_url="http://hub.test",
        cookie_secure=None,
    )
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)
    service = FakeJobService(settings)
    state = FakeLiveState(VISIBLE)
    application = create_app(
        settings,
        job_service=cast("JobService", service),
        live_state=cast("LiveState", state),
    )

    def override_db() -> Iterator[Session]:
        session = factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = override_db
    client = TestClient(application)
    try:
        yield Env(
            app=application,
            client=client,
            factory=factory,
            settings=settings,
            service=service,
            state=state,
        )
    finally:
        client.close()
        engine.dispose()


def _seed_user(env: Env, email: str = "admin@example.com", role: str = "admin") -> int:
    with env.factory() as db:
        user = User(
            email=email,
            name=email.split("@")[0],
            password_hash=hash_password(PASSWORD),
            role=role,
            language="en",
            active=True,
            must_change_password=False,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return int(user.id)


def _login(client: TestClient, email: str = "admin@example.com") -> TestClient:
    response = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return client


def _csrf(client: TestClient) -> str:
    token = client.cookies.get(CSRF_COOKIE)
    assert token
    return str(token)


def _mutation_headers(client: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: _csrf(client)}


def _audit(env: Env, action: str) -> list[AuditEntry]:
    with env.factory() as db:
        return list(
            db.scalars(
                select(AuditEntry).where(AuditEntry.action == action).order_by(AuditEntry.id)
            )
        )


def test_admin_and_viewer_can_create_actions(env: Env) -> None:
    admin_id = _seed_user(env)
    _seed_user(env, "viewer@example.com", "viewer")
    _login(env.client)

    response = env.client.post(
        "/api/projects/alpha/actions",
        json={"action": "start"},
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["project"] == "alpha"
    assert body["type"] == "start"
    assert body["status"] == "queued"
    assert body["log_path"].startswith("jobs/")
    assert body["user_id"] == admin_id
    audit = _audit(env, "job.create")
    assert len(audit) == 1
    assert audit[0].target == "alpha"
    assert audit[0].details["action"] == "start"

    viewer = TestClient(env.app)
    try:
        _login(viewer, "viewer@example.com")
        response = viewer.post(
            "/api/projects/beta/actions",
            json={"action": "restart"},
            headers=_mutation_headers(viewer),
        )
    finally:
        viewer.close()

    assert response.status_code == 201, response.text
    assert response.json()["project"] == "beta"
    assert len(env.service.jobs) == 2


@pytest.mark.parametrize("name", ["ddev-hub", "audit", "unknown"])
def test_action_on_hidden_or_unknown_project_is_404(env: Env, name: str) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.post(
        f"/api/projects/{name}/actions",
        json={"action": "start"},
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "web.not_found"
    assert env.service.jobs == {}


def test_action_invalid_body_is_422(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.post(
        "/api/projects/alpha/actions",
        json={"action": "destroy"},
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "web.validation_error"


def test_action_requires_csrf(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.post("/api/projects/alpha/actions", json={"action": "start"})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "web.csrf_invalid"
    assert env.service.jobs == {}


def test_action_requires_session(env: Env) -> None:
    _seed_user(env)
    client = TestClient(env.app)
    try:
        response = client.post(
            "/api/projects/alpha/actions",
            json={"action": "start"},
            headers={CSRF_HEADER: "anything"},
        )
    finally:
        client.close()

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "web.unauthorized"


def test_action_on_busy_project_is_409(env: Env) -> None:
    _seed_user(env)
    env.service.seed_job("alpha", status="queued")
    _login(env.client)

    response = env.client.post(
        "/api/projects/alpha/actions",
        json={"action": "start"},
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "web.conflict"
    assert len(env.service.jobs) == 1


def test_bulk_creates_one_job_per_visible_project(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.post(
        "/api/projects/bulk",
        json={"action": "stop", "projects": ["alpha", "beta"]},
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert {job["project"] for job in body["jobs"]} == {"alpha", "beta"}
    assert body["errors"] == []
    assert len(env.service.jobs) == 2
    assert len(_audit(env, "job.create")) == 2


def test_bulk_reports_busy_project_and_keeps_going(env: Env) -> None:
    _seed_user(env)
    env.service.seed_job("gamma", status="queued")
    _login(env.client)

    response = env.client.post(
        "/api/projects/bulk",
        json={"action": "start", "projects": ["alpha", "gamma", "beta"]},
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert {job["project"] for job in body["jobs"]} == {"alpha", "beta"}
    assert body["errors"] == [{"project": "gamma", "code": "web.conflict"}]
    assert len(env.service.jobs) == 3


def test_bulk_ignores_invalid_and_invisible_names(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.post(
        "/api/projects/bulk",
        json={"action": "start", "projects": ["bad name!", "audit"]},
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["jobs"] == []
    assert body["errors"] == [
        {"project": "bad name!", "code": "web.not_found"},
        {"project": "audit", "code": "web.not_found"},
    ]
    assert env.service.jobs == {}


def test_bulk_rejects_empty_or_oversized_list(env: Env) -> None:
    _seed_user(env)
    _login(env.client)
    headers = _mutation_headers(env.client)

    empty = env.client.post(
        "/api/projects/bulk",
        json={"action": "start", "projects": []},
        headers=headers,
    )
    too_many = env.client.post(
        "/api/projects/bulk",
        json={"action": "start", "projects": [f"p{index}" for index in range(51)]},
        headers=headers,
    )

    assert empty.status_code == 422
    assert too_many.status_code == 422


def test_list_jobs_is_newest_first_and_filters(env: Env) -> None:
    _seed_user(env, "viewer@example.com", "viewer")
    now = datetime.now(UTC)
    oldest = env.service.seed_job("alpha", status="success", created_at=now - timedelta(minutes=2))
    running = env.service.seed_job(
        "beta", status="running", action="restart", created_at=now - timedelta(minutes=1)
    )
    newest = env.service.seed_job("alpha", status="queued", created_at=now)
    _login(env.client, "viewer@example.com")

    response = env.client.get("/api/jobs")

    assert response.status_code == 200, response.text
    assert [job["id"] for job in response.json()["jobs"]] == [
        newest.id,
        running.id,
        oldest.id,
    ]

    filtered = env.client.get("/api/jobs", params={"status": "running", "project": "beta"})
    assert filtered.status_code == 200
    assert [job["id"] for job in filtered.json()["jobs"]] == [running.id]

    empty = env.client.get("/api/jobs", params={"project": "gamma"})
    assert empty.status_code == 200
    assert empty.json() == {"jobs": []}


def test_list_jobs_rejects_invalid_filters(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    bad_status = env.client.get("/api/jobs", params={"status": "unknown"})
    bad_project = env.client.get("/api/jobs", params={"project": "../etc"})

    assert bad_status.status_code == 422
    assert bad_project.status_code == 422


def test_job_detail_and_unknown(env: Env) -> None:
    _seed_user(env)
    job = env.service.seed_job("alpha", status="success", exit_code=0, log="done\n")
    _login(env.client)

    response = env.client.get(f"/api/jobs/{job.id}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == job.id
    assert body["status"] == "success"
    assert body["exit_code"] == 0
    assert set(body) == {
        "id",
        "type",
        "project",
        "status",
        "user_id",
        "created_at",
        "started_at",
        "finished_at",
        "exit_code",
        "log_path",
        "error",
    }

    missing = env.client.get("/api/jobs/unknown")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "web.not_found"


def test_admin_cancels_a_job_and_audits_it(env: Env) -> None:
    admin_id = _seed_user(env)
    job = env.service.seed_job("alpha", status="running")
    _login(env.client)

    response = env.client.post(
        f"/api/jobs/{job.id}/cancel",
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"
    audit = _audit(env, "job.cancel")
    assert len(audit) == 1
    assert audit[0].user_id == admin_id
    assert audit[0].target == "alpha"


def test_viewer_cannot_cancel(env: Env) -> None:
    _seed_user(env)
    _seed_user(env, "viewer@example.com", "viewer")
    job = env.service.seed_job("alpha", status="queued")
    _login(env.client, "viewer@example.com")

    response = env.client.post(
        f"/api/jobs/{job.id}/cancel",
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "web.forbidden"
    assert env.service.jobs[job.id].status == "queued"


def test_cancel_finished_job_is_409_and_unknown_is_404(env: Env) -> None:
    _seed_user(env)
    finished = env.service.seed_job("alpha", status="success", exit_code=0)
    _login(env.client)

    response = env.client.post(
        f"/api/jobs/{finished.id}/cancel",
        headers=_mutation_headers(env.client),
    )
    missing = env.client.post(
        "/api/jobs/unknown/cancel",
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "web.conflict"
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "web.not_found"


async def test_job_log_frames_replays_live_lines_then_ends(env: Env) -> None:
    job = env.service.seed_job("alpha", status="running", log="old line\n")
    frames = job_log_frames(cast("JobService", env.service), job.id)

    first = await anext(frames)
    assert first == {"event": "log", "data": "old line", "id": "1"}
    # The subscription is registered before the persisted file is read.
    assert env.service.calls.index(("subscribe", job.id)) < env.service.calls.index(
        ("read", job.id)
    )

    env.service.queue(job.id).put_nowait("live line")
    second = await anext(frames)
    assert second == {"event": "log", "data": "live line", "id": "2"}

    job.status = "success"
    job.exit_code = 0
    env.service.queue(job.id).put_nowait(None)
    end = await anext(frames)
    assert end["event"] == "end"
    assert json.loads(end["data"]) == {"status": "success", "exit_code": 0}

    with pytest.raises(StopAsyncIteration):
        await anext(frames)

    assert env.service.closed_subscriptions == 1
    assert all(subscription.closed for subscription in env.service.subscriptions)


def test_finished_job_logs_replay_then_end_with_sse_headers(env: Env) -> None:
    _seed_user(env)
    job = env.service.seed_job(
        "alpha",
        status="failed",
        exit_code=2,
        log="first\nsecond\n",
    )
    _login(env.client)

    with env.client.stream("GET", f"/api/jobs/{job.id}/logs") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        body = "".join(response.iter_text())

    assert "event: log" in body
    assert "data: first" in body
    assert "data: second" in body
    assert "event: end" in body
    assert '"status":"failed"' in body
    assert '"exit_code":2' in body
    assert env.service.closed_subscriptions == 1
    assert all(subscription.closed for subscription in env.service.subscriptions)


def test_logs_unknown_job_is_404_and_requires_session(env: Env) -> None:
    _seed_user(env)
    anonymous = TestClient(env.app)
    try:
        unauthorized = anonymous.get("/api/jobs/unknown/logs")
    finally:
        anonymous.close()
    _login(env.client)

    missing = env.client.get("/api/jobs/unknown/logs")

    assert unauthorized.status_code == 401
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "web.not_found"


def test_download_job_logs_returns_the_persisted_file(env: Env) -> None:
    _seed_user(env)
    job = env.service.seed_job("alpha", status="success", log="first\nsecond\n")
    _login(env.client)

    response = env.client.get(f"/api/jobs/{job.id}/logs.txt")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["content-disposition"] == (f'attachment; filename="{job.id}.log"')
    assert response.text == "first\nsecond\n"


def test_download_job_logs_is_empty_when_the_file_is_absent(env: Env) -> None:
    _seed_user(env)
    job = env.service.seed_job("alpha", status="success", log="")
    _login(env.client)

    response = env.client.get(f"/api/jobs/{job.id}/logs.txt")

    assert response.status_code == 200
    assert response.text == ""
    assert response.headers["content-disposition"].endswith(f'filename="{job.id}.log"')


def test_download_job_logs_unknown_job_is_404_and_requires_session(env: Env) -> None:
    _seed_user(env)
    anonymous = TestClient(env.app)
    try:
        unauthorized = anonymous.get("/api/jobs/unknown/logs.txt")
    finally:
        anonymous.close()
    _login(env.client)

    missing = env.client.get("/api/jobs/unknown/logs.txt")

    assert unauthorized.status_code == 401
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "web.not_found"


def test_job_routes_answer_503_without_a_service(env: Env) -> None:
    _seed_user(env)
    _login(env.client)
    env.app.state.job_service = None

    listing = env.client.get("/api/jobs")
    detail = env.client.get("/api/jobs/anything")
    action = env.client.post(
        "/api/projects/alpha/actions",
        json={"action": "start"},
        headers=_mutation_headers(env.client),
    )

    assert [response.status_code for response in (listing, detail, action)] == [503, 503, 503]
    assert all(
        response.json()["error"]["code"] == "web.not_ready"
        for response in (listing, detail, action)
    )


def test_job_log_stream_closes_when_session_is_revoked(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stream_module, "SESSION_REVALIDATE_SECONDS", 0.1)
    user_id = _seed_user(env)
    job = env.service.seed_job("alpha", status="running")
    env.service.paced_lines = 200
    env.service.paced_delay = 0.01
    _login(env.client)

    started = time.monotonic()
    with env.client.stream("GET", f"/api/jobs/{job.id}/logs") as response:
        assert response.status_code == 200
        with env.factory() as db:
            revoke_user_sessions(db, user_id)
        body = "".join(response.iter_text())
    elapsed = time.monotonic() - started

    assert env.service.closed_subscriptions == 1
    assert body.count("event: log") < 200
    assert elapsed < 1.5
