"""Tests for the dashboard and host-metric routes.

Both endpoints are read-only: a temporary SQLite database plus a fake
``LiveState`` are enough. No Docker, ddev or agent socket is touched.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from hub_web.agent_client import AgentClient
from hub_web.auth import hash_password
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings, get_db
from hub_web.main import create_app
from hub_web.models import AuditEntry, Job, User
from hub_web.state import LiveState

PASSWORD = "correct horse battery"
ADMIN = "admin@example.com"
VIEWER = "viewer@example.com"
PASSWORD_HASH = hash_password(PASSWORD)


class FakeLiveState:
    """Projects, host ring and connection flag held in memory."""

    def __init__(self, projects: list[dict[str, object]], *, connected: bool = True) -> None:
        self._projects = projects
        self.agent_connected = connected
        self.host_samples: list[dict[str, object]] = []
        self.host_calls: list[float] = []

    def projects(self) -> list[dict[str, object]]:
        return [dict(project) for project in self._projects]

    def replace_projects(self, projects: list[dict[str, object]]) -> None:
        self._projects = projects

    def host_metrics(self, seconds: float = 900.0) -> list[dict[str, object]]:
        self.host_calls.append(seconds)
        return [dict(sample) for sample in self.host_samples]

    def set_excluded_projects(self, names: object) -> None:
        del names

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


class FakeAgentClient:
    """The dashboard never calls the agent; only ``close`` can be reached."""

    async def close(self) -> None:
        return None


@dataclass
class Env:
    app: FastAPI
    client: TestClient
    factory: sessionmaker[Session]
    settings: Settings
    state: FakeLiveState


def _project(name: str, status: str) -> dict[str, object]:
    return {
        "name": name,
        "approot": f"/sites/{name}",
        "status": status,
        "cpu_percent": 0.0,
        "memory_mb": 0.0,
        "disk_bytes": 0,
        "type": "php",
        "cms": "",
        "php_version": "8.3",
        "branch": "main",
    }


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[Env]:
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        session_ttl_seconds=3600,
        allowed_ips="127.0.0.1",
        public_url="http://hub.test",
        cookie_secure=None,
    )
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)

    state = FakeLiveState(
        [
            _project("alpha", "running"),
            _project("beta", "stopped"),
            _project("gamma", "degraded"),
            _project("delta", "missing"),
        ]
    )
    application = create_app(
        settings,
        agent_client=cast("AgentClient", FakeAgentClient()),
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


def _seed_job(
    env: Env,
    *,
    project: str,
    status: str,
    created_at: datetime,
    user_id: int | None,
) -> None:
    with env.factory() as db:
        db.add(
            Job(
                id=f"{project}-{status}-{created_at.timestamp()}",
                project=project,
                type="start",
                status=status,
                user_id=user_id,
                created_at=created_at,
                exit_code=0 if status == "success" else None,
            )
        )
        db.commit()


def _seed_audit(env: Env, *, at: datetime, user_id: int, action: str = "job.create") -> None:
    with env.factory() as db:
        db.add(
            AuditEntry(
                at=at,
                user_id=user_id,
                ip="127.0.0.1",
                action=action,
                target="alpha",
                result="success",
                details={},
            )
        )
        db.commit()


def test_dashboard_requires_auth_and_allows_viewer(env: Env) -> None:
    _seed_user(env)
    _seed_user(env, VIEWER, "viewer")

    anonymous = TestClient(env.app)
    try:
        unauthorized = anonymous.get("/api/dashboard")
    finally:
        anonymous.close()
    assert unauthorized.status_code == 401
    assert unauthorized.json()["error"]["code"] == "web.unauthorized"

    viewer = TestClient(env.app)
    try:
        _login(viewer, VIEWER)
        response = viewer.get("/api/dashboard")
    finally:
        viewer.close()
    assert response.status_code == 200


def test_dashboard_kpis_alerts_activity_jobs_and_host(env: Env) -> None:
    admin_id = _seed_user(env)
    now = datetime.now(UTC)
    env.state.agent_connected = False
    env.state.host_samples = [
        {
            "cpu_percent": 12.5,
            "disks": [
                {"mount": "/", "percent": 90.0},
                {"mount": "/data", "percent": 50.0},
            ],
            "timestamp": "2026-12-02T08:00:00+00:00",
        }
    ]
    for index in range(15):
        _seed_audit(env, at=now - timedelta(minutes=index), user_id=admin_id)
    for index in range(25):
        status = "running" if index % 2 == 0 else "queued"
        _seed_job(
            env,
            project="alpha",
            status=status,
            created_at=now - timedelta(minutes=index),
            user_id=admin_id,
        )
    _seed_job(
        env,
        project="alpha",
        status="success",
        created_at=now - timedelta(hours=1),
        user_id=admin_id,
    )
    _login(env.client)

    response = env.client.get("/api/dashboard")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["kpis"] == {
        "total": 4,
        "running": 1,
        "stopped": 1,
        "degraded": 1,
        "missing": 1,
        "jobs_running": 13,
        "jobs_queued": 12,
    }

    codes = [alert["code"] for alert in body["alerts"]]
    assert codes == ["agent.down", "project.degraded", "project.missing", "host.disk_high"]
    assert body["alerts"][0]["params"] == {}
    assert body["alerts"][1] == {
        "code": "project.degraded",
        "severity": "warning",
        "params": {"project": "gamma"},
    }
    assert body["alerts"][2] == {
        "code": "project.missing",
        "severity": "warning",
        "params": {"project": "delta"},
    }
    assert body["alerts"][3]["params"] == {"mount": "/", "percent": 90.0}

    assert len(body["recent_activity"]) == 10
    activity_times = [entry["at"] for entry in body["recent_activity"]]
    assert activity_times == sorted(activity_times, reverse=True)
    assert all(entry["user_email"] == ADMIN for entry in body["recent_activity"])

    assert len(body["running_jobs"]) == 20
    assert {job["status"] for job in body["running_jobs"]} == {"running", "queued"}
    job_times = [job["created_at"] for job in body["running_jobs"]]
    assert job_times == sorted(job_times, reverse=True)

    assert body["host"]["cpu_percent"] == 12.5
    assert body["agent_connected"] is False


def test_dashboard_ip_filter_alert_is_admin_only(env: Env) -> None:
    _seed_user(env)
    _seed_user(env, VIEWER, "viewer")
    env.settings.allowed_ips = ""

    _login(env.client)
    admin_response = env.client.get("/api/dashboard")

    viewer = TestClient(env.app)
    try:
        _login(viewer, VIEWER)
        viewer_response = viewer.get("/api/dashboard")
    finally:
        viewer.close()

    assert admin_response.status_code == 200
    assert {
        "code": "security.ip_filter_disabled",
        "severity": "warning",
        "params": {},
    } in admin_response.json()["alerts"]
    assert viewer_response.status_code == 200
    assert "security.ip_filter_disabled" not in [
        alert["code"] for alert in viewer_response.json()["alerts"]
    ]


def test_dashboard_healthy_without_host_has_no_alerts(env: Env) -> None:
    _seed_user(env)
    env.state.replace_projects(
        [
            _project("alpha", "running"),
            _project("beta", "stopped"),
        ]
    )
    _login(env.client)

    response = env.client.get("/api/dashboard")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["alerts"] == []
    assert body["host"] is None
    assert body["agent_connected"] is True
    assert body["kpis"]["total"] == 2
    assert body["kpis"]["jobs_running"] == 0
    assert body["kpis"]["jobs_queued"] == 0


def test_host_metrics_route_returns_points_and_truncates(env: Env) -> None:
    _seed_user(env)
    env.state.host_samples = [{"cpu_percent": 3.0}, {"cpu_percent": 4.0}]
    _login(env.client)

    default = env.client.get("/api/metrics/host")
    five_minutes = env.client.get("/api/metrics/host", params={"range": "5m"})
    six_hours = env.client.get("/api/metrics/host", params={"range": "6h"})

    assert default.status_code == 200
    assert default.json() == {
        "range": "15m",
        "seconds": 900,
        "points": [{"cpu_percent": 3.0}, {"cpu_percent": 4.0}],
    }
    assert five_minutes.json()["seconds"] == 300
    assert six_hours.json()["range"] == "6h"
    assert six_hours.json()["seconds"] == 900
    assert env.state.host_calls == [900.0, 300.0, 900.0]


def test_host_metrics_require_auth_and_reject_invalid_range(env: Env) -> None:
    _seed_user(env)
    anonymous = TestClient(env.app)
    try:
        unauthorized = anonymous.get("/api/metrics/host")
    finally:
        anonymous.close()
    assert unauthorized.status_code == 401

    _login(env.client)
    invalid = env.client.get("/api/metrics/host", params={"range": "2h"})
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "web.validation_error"
