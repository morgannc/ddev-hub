"""Tests for the read-only role matrix endpoint (``GET /api/roles``).

Temporary SQLite database, an injected ``get_db`` override and the real auth
cookies: no Docker, no ddev and no agent socket is touched.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from hub_web.auth import SESSION_COOKIE, create_session, hash_password
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings, get_db
from hub_web.main import create_app
from hub_web.models import User

PASSWORD = "correct horse battery"
EXPECTED_PERMISSIONS = [
    "projects.view",
    "projects.logs",
    "projects.control",
    "projects.meta",
    "jobs.view",
    "jobs.cancel",
    "users.manage",
    "settings.manage",
    "audit.view",
]
VIEWER_GRANTED = {"projects.view", "projects.logs", "projects.control", "jobs.view"}


@dataclass
class Env:
    app: FastAPI
    client: TestClient
    factory: sessionmaker[Session]


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[Env]:
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'hub.db'}", session_ttl_seconds=3600)
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)
    application = create_app(settings)

    def override_db() -> Iterator[Session]:
        session = factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = override_db
    client = TestClient(application)
    try:
        yield Env(app=application, client=client, factory=factory)
    finally:
        client.close()
        engine.dispose()


def _seed(factory: sessionmaker[Session], email: str, role: str) -> int:
    with factory() as db:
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


def _seed_session(factory: sessionmaker[Session], user_id: int) -> str:
    with factory() as db:
        user = db.get(User, user_id)
        assert user is not None
        return create_session(
            db, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=7 * 24 * 3600
        ).token


def _client_with_session(env: Env, token: str) -> TestClient:
    client = TestClient(env.app)
    client.cookies.set(SESSION_COOKIE, token)
    return client


def test_roles_matrix_for_admin(env: Env) -> None:
    admin_id = _seed(env.factory, "admin@example.com", "admin")
    client = _client_with_session(env, _seed_session(env.factory, admin_id))
    try:
        response = client.get("/api/roles")
    finally:
        client.close()

    assert response.status_code == 200, response.text
    rows = response.json()["permissions"]
    assert [row["key"] for row in rows] == EXPECTED_PERMISSIONS
    assert len(rows) == 9
    assert all(row["admin"] is True for row in rows)
    assert {row["key"] for row in rows if row["viewer"]} == VIEWER_GRANTED
    assert sum(1 for row in rows if row["viewer"]) == 4


def test_roles_forbidden_for_viewer(env: Env) -> None:
    viewer_id = _seed(env.factory, "viewer@example.com", "viewer")
    client = _client_with_session(env, _seed_session(env.factory, viewer_id))
    try:
        response = client.get("/api/roles")
    finally:
        client.close()

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "web.forbidden"


def test_roles_unauthorized_for_anonymous(env: Env) -> None:
    response = env.client.get("/api/roles")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "web.unauthorized"
