"""Tests for the project read, metadata, activity and log-proxy routes.

Every test injects a fake ``LiveState`` and a fake ``AgentClient`` and uses a
temporary SQLite database: no Docker, no ddev, no Unix socket and no real
project action is ever touched. Login goes through the real route so cookies
and CSRF exercise the production path.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from hub_web.agent_client import AgentClient, AgentUnavailable
from hub_web.auth import CSRF_COOKIE, CSRF_HEADER, hash_password, revoke_user_sessions
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings, get_db
from hub_web.main import create_app
from hub_web.models import AuditEntry, Job, ProjectMeta, User
from hub_web.routes import stream as stream_module
from hub_web.routes.projects import project_log_frames
from hub_web.state import LiveState

PASSWORD = "correct horse battery"
ADMIN = "admin@example.com"
VIEWER = "viewer@example.com"
PASSWORD_HASH = hash_password(PASSWORD)


class FakeLiveState:
    """Visible projects and metric rings held fully in memory."""

    def __init__(
        self,
        projects: dict[str, dict[str, object]],
        *,
        agent_connected: bool = True,
    ) -> None:
        self._projects = projects
        self.agent_connected = agent_connected
        self.host_samples: list[dict[str, object]] = []
        self.project_samples: dict[str, list[dict[str, object]]] = {}
        self.host_calls: list[float] = []
        self.metric_calls: list[tuple[str, float]] = []

    def projects(self) -> list[dict[str, object]]:
        return [dict(self._projects[name]) for name in sorted(self._projects)]

    def replace_projects(self, projects: dict[str, dict[str, object]]) -> None:
        self._projects = projects

    def get_project(self, name: str) -> dict[str, object] | None:
        project = self._projects.get(name)
        return dict(project) if project is not None else None

    def host_metrics(self, seconds: float = 900.0) -> list[dict[str, object]]:
        self.host_calls.append(seconds)
        return [dict(sample) for sample in self.host_samples]

    def project_metrics(self, name: str, seconds: float = 900.0) -> list[dict[str, object]]:
        self.metric_calls.append((name, seconds))
        return [dict(sample) for sample in self.project_samples.get(name, [])]

    def set_excluded_projects(self, names: object) -> None:
        del names

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


class FakeAgentClient:
    """Agent stand-in with health, a scripted log stream and a close counter."""

    def __init__(self) -> None:
        self.healthy = True
        self.health_raises = False
        self.log_events: list[dict[str, object]] = []
        self.log_error = False
        self.log_delay = 0.0
        self.calls: list[tuple[str, str, int]] = []
        self.closed = 0

    async def health(self) -> bool:
        if self.health_raises:
            raise RuntimeError("boom")
        return self.healthy

    def stream_logs(self, name: str, service: str, tail: int) -> AsyncIterator[dict[str, object]]:
        self.calls.append((name, service, tail))
        events = list(self.log_events)
        raise_error = self.log_error
        delay = self.log_delay

        async def generator() -> AsyncIterator[dict[str, object]]:
            try:
                for event in events:
                    yield event
                    if delay:
                        await asyncio.sleep(delay)
                if raise_error:
                    raise AgentUnavailable("agent dropped")
            finally:
                self.closed += 1

        return generator()

    async def close(self) -> None:
        return None


@dataclass
class Env:
    app: FastAPI
    client: TestClient
    factory: sessionmaker[Session]
    settings: Settings
    state: FakeLiveState
    agent: FakeAgentClient


def _project(name: str, **values: object) -> dict[str, object]:
    project: dict[str, object] = {
        "name": name,
        "approot": f"/sites/{name}",
        "status": "running",
        "self": False,
        "outside_root": False,
        "cpu_percent": 0.0,
        "memory_mb": 0.0,
        "disk_bytes": 0,
        "type": "php",
        "cms": "",
        "php_version": "8.3",
        "branch": "main",
        "urls": [],
    }
    project.update(values)
    return project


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

    projects = {
        "alpha": _project("alpha", cpu_percent=10.0, memory_mb=100.0, disk_bytes=1000),
        "beta": _project("beta", cpu_percent=30.0, memory_mb=50.0, disk_bytes=3000),
        "gamma": _project("gamma", cpu_percent=20.0, memory_mb=75.0, disk_bytes=2000),
    }
    state = FakeLiveState(projects)
    agent = FakeAgentClient()
    application = create_app(
        settings,
        agent_client=cast("AgentClient", agent),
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
            state=state,
            agent=agent,
        )
    finally:
        client.close()
        engine.dispose()


def _seed_user(env: Env, email: str = ADMIN, role: str = "admin") -> int:
    with env.factory() as db:
        user = User(
            email=email,
            name=email.split("@")[0],
            password_hash=PASSWORD_HASH,
            role=role,
            language="en",
            active=True,
            must_change_password=False,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return int(user.id)


def _login(client: TestClient, email: str = ADMIN) -> TestClient:
    response = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return client


def _csrf(client: TestClient) -> str:
    token = client.cookies.get(CSRF_COOKIE)
    assert token
    return str(token)


def _headers(client: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: _csrf(client)}


def _seed_meta(env: Env, name: str, *, tags: list[str], owner: str) -> None:
    with env.factory() as db:
        db.add(ProjectMeta(project=name, tags=tags, owner=owner))
        db.commit()


def _seed_audit(
    env: Env,
    *,
    target: str,
    action: str = "job.create",
    user_id: int | None = None,
    at: datetime | None = None,
) -> None:
    with env.factory() as db:
        db.add(
            AuditEntry(
                at=at or datetime.now(UTC),
                user_id=user_id,
                ip="127.0.0.1",
                action=action,
                target=target,
                result="success",
                details={"action": "start"},
            )
        )
        db.commit()


def _seed_job(
    env: Env,
    *,
    project: str,
    status: str = "success",
    created_at: datetime | None = None,
    user_id: int | None = None,
) -> str:
    job_id = f"job-{project}-{status}-{created_at.timestamp() if created_at else 'now'}"
    with env.factory() as db:
        db.add(
            Job(
                id=job_id,
                project=project,
                type="start",
                status=status,
                user_id=user_id,
                created_at=created_at or datetime.now(UTC),
                exit_code=0 if status == "success" else None,
            )
        )
        db.commit()
    return job_id


def test_list_projects_merges_meta_and_hides_self(env: Env) -> None:
    _seed_user(env)
    _seed_meta(env, "alpha", tags=["backend", "prod"], owner="team-a")
    _seed_meta(env, "beta", tags=[], owner="team-b")
    _login(env.client)

    response = env.client.get("/api/projects")

    assert response.status_code == 200, response.text
    projects = {item["name"]: item for item in response.json()["projects"]}
    assert set(projects) == {"alpha", "beta", "gamma"}
    assert projects["alpha"]["tags"] == ["backend", "prod"]
    assert projects["alpha"]["owner"] == "team-a"
    assert projects["beta"]["tags"] == []
    assert projects["beta"]["owner"] == "team-b"
    assert projects["gamma"]["tags"] == []
    assert projects["gamma"]["owner"] == ""


def test_list_projects_filters(env: Env) -> None:
    _seed_user(env)
    env.state.replace_projects(
        {
            "alpha": _project(
                "alpha",
                status="running",
                type="php",
                php_version="8.3",
                approot="/sites/Alpha",
                cms="Drupal",
                branch="main",
            ),
            "beta": _project(
                "beta",
                status="running",
                type="nodejs",
                php_version="8.2",
                cms="",
                branch="feature/x",
            ),
            "gamma": _project(
                "gamma",
                status="stopped",
                type="php",
                php_version="8.3",
                cms="WordPress",
                branch="main",
            ),
        }
    )
    _seed_meta(env, "alpha", tags=["backend"], owner="team-a")
    _seed_meta(env, "beta", tags=["frontend"], owner="team-b")
    _seed_meta(env, "gamma", tags=[], owner="team-c")
    _login(env.client)

    def names(**params: str) -> list[str]:
        response = env.client.get("/api/projects", params=params)
        assert response.status_code == 200, response.text
        return [item["name"] for item in response.json()["projects"]]

    assert names(status="stopped") == ["gamma"]
    assert names(status="") == ["alpha", "beta", "gamma"]
    assert names(type="nodejs") == ["beta"]
    assert names(php="8.3") == ["alpha", "gamma"]
    assert names(tag="backend") == ["alpha"]
    assert names(owner="team-c") == ["gamma"]
    assert names(owner="") == []
    assert names(q="sites/ALPHA") == ["alpha"]
    assert names(q="drupal") == ["alpha"]
    assert names(q="FEATURE") == ["beta"]


def test_list_projects_sorts_ascending_and_descending(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    def names(sort: str) -> list[str]:
        response = env.client.get("/api/projects", params={"sort": sort})
        assert response.status_code == 200, response.text
        return [item["name"] for item in response.json()["projects"]]

    assert names("name") == ["alpha", "beta", "gamma"]
    assert names("-name") == ["gamma", "beta", "alpha"]
    assert names("cpu") == ["alpha", "gamma", "beta"]
    assert names("-cpu") == ["beta", "gamma", "alpha"]
    assert names("memory") == ["beta", "gamma", "alpha"]
    assert names("-disk") == ["beta", "gamma", "alpha"]


def test_invalid_sort_and_range_are_422(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    bad_sort = env.client.get("/api/projects", params={"sort": "bogus"})
    bad_range = env.client.get("/api/projects/alpha/metrics", params={"range": "2h"})

    assert bad_sort.status_code == 422
    assert bad_sort.json()["error"]["code"] == "web.validation_error"
    assert bad_range.status_code == 422
    assert bad_range.json()["error"]["code"] == "web.validation_error"


def test_reads_require_auth_and_allow_viewer(env: Env) -> None:
    _seed_user(env)
    _seed_user(env, VIEWER, "viewer")
    anonymous = TestClient(env.app)
    try:
        response = anonymous.get("/api/projects")
    finally:
        anonymous.close()
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "web.unauthorized"

    viewer = TestClient(env.app)
    try:
        _login(viewer, VIEWER)
        response = viewer.get("/api/projects")
    finally:
        viewer.close()
    assert response.status_code == 200


def test_project_detail_and_hidden_project(env: Env) -> None:
    _seed_user(env)
    _seed_meta(env, "alpha", tags=["backend"], owner="team-a")
    _login(env.client)

    response = env.client.get("/api/projects/alpha")

    assert response.status_code == 200, response.text
    assert response.json()["name"] == "alpha"
    assert response.json()["tags"] == ["backend"]
    assert response.json()["owner"] == "team-a"

    for name in ("ddev-hub", "audit"):
        hidden = env.client.get(f"/api/projects/{name}")
        assert hidden.status_code == 404
        assert hidden.json()["error"]["code"] == "web.not_found"


def test_project_metrics_window_is_truncated(env: Env) -> None:
    _seed_user(env)
    env.state.project_samples["alpha"] = [{"cpu_percent": 1.5, "memory_mb": 2.0}]
    _login(env.client)

    default = env.client.get("/api/projects/alpha/metrics")
    one_minute = env.client.get("/api/projects/alpha/metrics", params={"range": "1m"})
    one_hour = env.client.get("/api/projects/alpha/metrics", params={"range": "1h"})
    one_day = env.client.get("/api/projects/alpha/metrics", params={"range": "24h"})

    assert default.status_code == 200
    assert default.json() == {
        "range": "15m",
        "seconds": 900,
        "points": [{"cpu_percent": 1.5, "memory_mb": 2.0}],
    }
    assert one_minute.json()["seconds"] == 60
    assert one_hour.json()["range"] == "1h"
    assert one_hour.json()["seconds"] == 900
    assert one_day.json()["seconds"] == 900
    assert env.state.metric_calls == [
        ("alpha", 900.0),
        ("alpha", 60.0),
        ("alpha", 900.0),
        ("alpha", 900.0),
    ]

    hidden = env.client.get("/api/projects/ddev-hub/metrics")
    assert hidden.status_code == 404
    assert env.state.metric_calls == [
        ("alpha", 900.0),
        ("alpha", 60.0),
        ("alpha", 900.0),
        ("alpha", 900.0),
    ]


def test_project_activity_is_filtered_and_limited(env: Env) -> None:
    admin_id = _seed_user(env)
    now = datetime.now(UTC)
    for index in range(55):
        _seed_audit(
            env,
            target="alpha",
            user_id=admin_id,
            at=now - timedelta(minutes=index),
        )
    _seed_audit(env, target="beta", user_id=admin_id, at=now)
    _seed_job(env, project="alpha", status="success", created_at=now - timedelta(minutes=2))
    _seed_job(env, project="alpha", status="running", created_at=now)
    _seed_job(env, project="beta", status="success", created_at=now)
    _login(env.client)

    response = env.client.get("/api/projects/alpha/activity")

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["audit"]) == 50
    assert all(entry["target"] == "alpha" for entry in body["audit"])
    assert all(entry["user_email"] == ADMIN for entry in body["audit"])
    assert body["audit"][0]["at"] > body["audit"][-1]["at"]
    assert len(body["jobs"]) == 2
    assert all(job["project"] == "alpha" for job in body["jobs"])
    assert body["jobs"][0]["status"] == "running"

    hidden = env.client.get("/api/projects/ddev-hub/activity")
    assert hidden.status_code == 404


def test_admin_updates_meta_and_records_audit(env: Env) -> None:
    admin_id = _seed_user(env)
    _login(env.client)

    response = env.client.put(
        "/api/projects/alpha/meta",
        json={"tags": ["backend", "prod"], "owner": "team-a"},
        headers=_headers(env.client),
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"tags": ["backend", "prod"], "owner": "team-a"}
    with env.factory() as db:
        meta = db.get(ProjectMeta, "alpha")
        assert meta is not None
        assert meta.tags == ["backend", "prod"]
        assert meta.owner == "team-a"
        audit = db.scalars(select(AuditEntry).where(AuditEntry.action == "project.meta")).all()
        assert len(audit) == 1
        assert audit[0].target == "alpha"
        assert audit[0].user_id == admin_id
        assert audit[0].details == {"tags": ["backend", "prod"], "owner": "team-a"}

    updated = env.client.put(
        "/api/projects/alpha/meta",
        json={"tags": ["new"], "owner": "team-b"},
        headers=_headers(env.client),
    )

    assert updated.status_code == 200, updated.text
    with env.factory() as db:
        meta = db.get(ProjectMeta, "alpha")
        assert meta is not None
        assert meta.tags == ["new"]
        assert meta.owner == "team-b"
        assert len(db.scalars(select(ProjectMeta)).all()) == 1
        assert (
            len(db.scalars(select(AuditEntry).where(AuditEntry.action == "project.meta")).all())
            == 2
        )


def test_meta_forbidden_csrf_and_invisible_project(env: Env) -> None:
    _seed_user(env)
    _seed_user(env, VIEWER, "viewer")
    viewer = TestClient(env.app)
    try:
        _login(viewer, VIEWER)
        forbidden = viewer.put(
            "/api/projects/alpha/meta",
            json={"tags": [], "owner": ""},
            headers=_headers(viewer),
        )
    finally:
        viewer.close()
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "web.forbidden"

    _login(env.client)
    no_csrf = env.client.put(
        "/api/projects/alpha/meta",
        json={"tags": [], "owner": ""},
    )
    assert no_csrf.status_code == 403
    assert no_csrf.json()["error"]["code"] == "web.csrf_invalid"

    hidden = env.client.put(
        "/api/projects/ddev-hub/meta",
        json={"tags": [], "owner": ""},
        headers=_headers(env.client),
    )
    assert hidden.status_code == 404


@pytest.mark.parametrize(
    "tags",
    [
        [""],
        ["x" * 33],
        ["a", "a"],
        ["<script>"],
        [f"tag{index}" for index in range(21)],
    ],
)
def test_invalid_tags_are_422(env: Env, tags: list[str]) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.put(
        "/api/projects/alpha/meta",
        json={"tags": tags, "owner": "team"},
        headers=_headers(env.client),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "web.validation_error"


def test_owner_longer_than_limit_is_422(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.put(
        "/api/projects/alpha/meta",
        json={"tags": [], "owner": "x" * 121},
        headers=_headers(env.client),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "web.validation_error"


def test_logs_streams_sse_and_closes_agent_stream(env: Env) -> None:
    _seed_user(env, VIEWER, "viewer")
    env.agent.log_events = [
        {"type": "line", "stream": "stdout", "line": "hello"},
        {"type": "line", "stream": "stdout", "line": "world"},
        {"type": "exit", "code": 0},
    ]
    _login(env.client, VIEWER)

    with env.client.stream(
        "GET",
        "/api/projects/alpha/logs",
        params={"service": "web", "tail": 2},
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        body = "".join(response.iter_text())

    assert "event: log" in body
    assert "data: hello" in body
    assert "data: world" in body
    assert "event: end" in body
    assert '"code":0' in body
    assert env.agent.calls == [("alpha", "web", 2)]
    assert env.agent.closed == 1


async def test_project_log_frames_closes_stream_on_disconnect(env: Env) -> None:
    env.agent.log_events = [{"type": "line", "line": "first"}]
    frames = project_log_frames(cast("AgentClient", env.agent), "alpha", "web", 200)

    first = await anext(frames)
    assert first == {"event": "log", "data": "first"}

    await frames.aclose()

    assert env.agent.closed == 1


def test_logs_midstream_agent_failure_emits_error_frame(env: Env) -> None:
    _seed_user(env)
    env.agent.log_events = [{"type": "line", "line": "before"}]
    env.agent.log_error = True
    _login(env.client)

    with env.client.stream("GET", "/api/projects/alpha/logs") as response:
        assert response.status_code == 200
        body = "".join(response.iter_text())

    assert "data: before" in body
    assert "event: error" in body
    assert '"code":"web.agent_unavailable"' in body
    assert env.agent.closed == 1


def test_logs_agent_down_is_502(env: Env) -> None:
    _seed_user(env)
    env.agent.healthy = False
    _login(env.client)

    response = env.client.get("/api/projects/alpha/logs")

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "web.agent_unavailable"
    assert env.agent.calls == []


def test_logs_agent_health_exception_is_502(env: Env) -> None:
    _seed_user(env)
    env.agent.health_raises = True
    _login(env.client)

    response = env.client.get("/api/projects/alpha/logs")

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "web.agent_unavailable"


@pytest.mark.parametrize(
    "params",
    [
        {"service": "Web"},
        {"service": "web worker"},
        {"tail": 0},
        {"tail": 1001},
    ],
)
def test_logs_invalid_service_or_tail_is_422(env: Env, params: dict[str, object]) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.get("/api/projects/alpha/logs", params=params)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "web.validation_error"
    assert env.agent.calls == []


def test_logs_hidden_project_is_404(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.get("/api/projects/ddev-hub/logs")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "web.not_found"
    assert env.agent.calls == []


def test_logs_require_auth(env: Env) -> None:
    _seed_user(env)
    anonymous = TestClient(env.app)
    try:
        response = anonymous.get("/api/projects/alpha/logs")
    finally:
        anonymous.close()

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "web.unauthorized"


def test_list_projects_exposes_last_commit_when_no_hub_action(env: Env) -> None:
    _seed_user(env)
    env.state.replace_projects(
        {"alpha": _project("alpha", last_commit_at="2026-11-01T10:00:00+00:00")}
    )
    _login(env.client)

    response = env.client.get("/api/projects")

    assert response.status_code == 200, response.text
    project = response.json()["projects"][0]
    assert project["last_activity"] == "2026-11-01T10:00:00+00:00"


def test_last_activity_prefers_the_most_recent_hub_action(env: Env) -> None:
    _seed_user(env)
    env.state.replace_projects(
        {"alpha": _project("alpha", last_commit_at="2026-11-01T10:00:00+00:00")}
    )
    _seed_audit(env, target="alpha", at=datetime(2026, 11, 20, 9, 0, tzinfo=UTC))
    _seed_job(env, project="alpha", created_at=datetime(2026, 11, 10, 9, 0, tzinfo=UTC))
    _login(env.client)

    response = env.client.get("/api/projects")

    assert response.status_code == 200, response.text
    project = response.json()["projects"][0]
    assert project["last_activity"] == "2026-11-20T09:00:00+00:00"


def test_last_activity_falls_back_to_job_when_newer(env: Env) -> None:
    _seed_user(env)
    env.state.replace_projects(
        {"alpha": _project("alpha", last_commit_at="2026-11-01T10:00:00+00:00")}
    )
    _seed_audit(env, target="alpha", at=datetime(2026, 11, 2, 9, 0, tzinfo=UTC))
    _seed_job(env, project="alpha", created_at=datetime(2026, 11, 25, 9, 0, tzinfo=UTC))
    _login(env.client)

    response = env.client.get("/api/projects")

    assert response.status_code == 200, response.text
    project = response.json()["projects"][0]
    assert project["last_activity"] == "2026-11-25T09:00:00+00:00"


def test_last_activity_is_null_without_commit_or_action(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.get("/api/projects")

    assert response.status_code == 200, response.text
    assert all(item["last_activity"] is None for item in response.json()["projects"])


def test_get_project_includes_last_activity(env: Env) -> None:
    _seed_user(env)
    env.state.replace_projects(
        {"alpha": _project("alpha", last_commit_at="2026-11-01T10:00:00+00:00")}
    )
    _login(env.client)

    response = env.client.get("/api/projects/alpha")

    assert response.status_code == 200, response.text
    assert response.json()["last_activity"] == "2026-11-01T10:00:00+00:00"


def test_project_log_stream_closes_when_session_is_revoked(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stream_module, "SESSION_REVALIDATE_SECONDS", 0.1)
    user_id = _seed_user(env, VIEWER, "viewer")
    env.agent.log_events = [{"type": "line", "line": f"line {index}"} for index in range(200)]
    env.agent.log_delay = 0.01
    _login(env.client, VIEWER)

    started = time.monotonic()
    with env.client.stream("GET", "/api/projects/alpha/logs") as response:
        assert response.status_code == 200
        with env.factory() as db:
            revoke_user_sessions(db, user_id)
        body = "".join(response.iter_text())
    elapsed = time.monotonic() - started

    assert env.agent.closed == 1
    assert body.count("event: log") < 200
    assert elapsed < 1.5
