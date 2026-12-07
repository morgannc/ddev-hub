"""Tests for system information and the admin OpenAPI route.

The agent is replaced by an in-memory fake; the database is a temporary SQLite
file. No Docker, ddev or Unix socket is touched.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from hub_web.agent_client import AgentClient, AgentUnavailable
from hub_web.auth import hash_password
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings, get_db
from hub_web.main import create_app
from hub_web.models import User

PASSWORD = "correct horse battery"
ADMIN = "admin@example.com"
VIEWER = "viewer@example.com"

SYSTEM_PAYLOAD: dict[str, object] = {
    "ddev_version": "v1.25.5",
    "docker_version": "29.1.2",
    "os": "Docker Desktop",
    "hostname": "ddev-hub-hub-agent",
    "cpu_count": 8,
    "memory_total_bytes": 8217731072,
    "memory_available_bytes": 6527377408,
    "load_average": [0.74, 0.96, 1.0],
}


class FakeAgentClient:
    """Return a canned system payload or raise ``AgentUnavailable``."""

    def __init__(self) -> None:
        self.system_error: Exception | None = None
        self.calls = 0

    async def system(self) -> dict[str, object]:
        self.calls += 1
        if self.system_error is not None:
            raise self.system_error
        return dict(SYSTEM_PAYLOAD)

    async def close(self) -> None:
        return None


@dataclass
class Env:
    app: FastAPI
    client: TestClient
    factory: sessionmaker[Session]
    agent: FakeAgentClient


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[Env]:
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        session_ttl_seconds=3600,
        allowed_ips="192.168.1.0/24",
        public_url="https://hub.example.com",
    )
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)
    agent = FakeAgentClient()
    application = create_app(settings, agent_client=cast("AgentClient", agent))

    def override_db() -> Iterator[Session]:
        session = factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = override_db
    client = TestClient(application)
    try:
        yield Env(app=application, client=client, factory=factory, agent=agent)
    finally:
        client.close()
        engine.dispose()


def _seed_user(env: Env, email: str = ADMIN, role: str = "admin") -> int:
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


def _login(client: TestClient, email: str = ADMIN) -> TestClient:
    response = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return client


def test_system_info_agent_ok_returns_versions_and_settings(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.get("/api/system/info")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "hub_version": "0.1.0",
        "agent": "ok",
        "ip_filter_enabled": True,
        "public_url": "https://hub.example.com",
        "ddev_version": "v1.25.5",
        "docker_version": "29.1.2",
        "os": "Docker Desktop",
        "hostname": "ddev-hub-hub-agent",
        "cpu_count": 8,
        "memory_total_bytes": 8217731072,
        "memory_available_bytes": 6527377408,
        "load_average": [0.74, 0.96, 1.0],
    }
    assert env.agent.calls == 1


def test_system_info_agent_down_is_200_with_null_versions(env: Env) -> None:
    _seed_user(env)
    env.agent.system_error = AgentUnavailable("agent unavailable")
    _login(env.client)

    response = env.client.get("/api/system/info")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["agent"] == "down"
    assert body["hub_version"] == "0.1.0"
    assert body["ip_filter_enabled"] is True
    assert body["public_url"] == "https://hub.example.com"
    assert body["ddev_version"] is None
    assert body["docker_version"] is None
    assert body["os"] is None
    assert body["cpu_count"] is None
    assert body["memory_total_bytes"] is None
    assert body["load_average"] is None


def test_system_info_without_agent_is_down(env: Env) -> None:
    _seed_user(env)
    env.app.state.agent_client = None
    _login(env.client)

    response = env.client.get("/api/system/info")

    assert response.status_code == 200, response.text
    assert response.json()["agent"] == "down"
    assert env.agent.calls == 0


def test_system_info_requires_authentication(env: Env) -> None:
    anonymous = TestClient(env.app)
    try:
        response = anonymous.get("/api/system/info")
    finally:
        anonymous.close()

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "web.unauthorized"


def test_openapi_is_admin_only(env: Env) -> None:
    _seed_user(env)
    _seed_user(env, VIEWER, "viewer")

    anonymous = TestClient(env.app)
    try:
        unauthorized = anonymous.get("/api/openapi.json")
    finally:
        anonymous.close()
    assert unauthorized.status_code == 401
    assert unauthorized.json()["error"]["code"] == "web.unauthorized"

    viewer = TestClient(env.app)
    try:
        _login(viewer, VIEWER)
        forbidden = viewer.get("/api/openapi.json")
    finally:
        viewer.close()
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "web.forbidden"

    _login(env.client)
    response = env.client.get("/api/openapi.json")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    schema = response.json()
    assert schema["info"]["title"] == "DDEV Hub API"
    assert "/api/settings" in schema["paths"]
    assert "/api/profile/password" in schema["paths"]


def test_public_docs_and_openapi_are_disabled(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    for path in ("/docs", "/redoc", "/openapi.json"):
        response = env.client.get(path)
        assert response.status_code == 404, path
