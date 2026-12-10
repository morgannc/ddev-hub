"""Tests for the profile routes.

A temporary SQLite database and the real login/CSRF path are enough: the
profile routes never call the agent, Docker or ddev.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from hub_web.auth import CSRF_COOKIE, CSRF_HEADER, hash_password, verify_password
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings, get_db
from hub_web.main import create_app
from hub_web.models import AuditEntry, User

PASSWORD = "correct horse battery"
NEW_PASSWORD = "a much better passphrase"
ADMIN = "admin@example.com"
VIEWER = "viewer@example.com"

VIEWER_PERMISSIONS = ["projects.view", "projects.logs", "projects.control", "jobs.view"]


@dataclass
class Env:
    app: FastAPI
    client: TestClient
    factory: sessionmaker[Session]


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


def _seed_user(
    env: Env,
    email: str = ADMIN,
    role: str = "admin",
    *,
    must_change_password: bool = False,
) -> int:
    with env.factory() as db:
        user = User(
            email=email,
            name=email.split("@")[0],
            password_hash=hash_password(PASSWORD),
            role=role,
            language="en",
            active=True,
            must_change_password=must_change_password,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return int(user.id)


def _login(client: TestClient, email: str = ADMIN, password: str = PASSWORD) -> TestClient:
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return client


def _csrf(client: TestClient) -> str:
    token = client.cookies.get(CSRF_COOKIE)
    assert token
    return str(token)


def _headers(client: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: _csrf(client)}


def _audit(env: Env, action: str) -> list[AuditEntry]:
    with env.factory() as db:
        return list(
            db.scalars(
                select(AuditEntry).where(AuditEntry.action == action).order_by(AuditEntry.id)
            )
        )


def test_profile_requires_auth_and_allows_viewer(env: Env) -> None:
    _seed_user(env)
    _seed_user(env, VIEWER, "viewer")

    anonymous = TestClient(env.app)
    try:
        unauthorized = anonymous.get("/api/profile")
    finally:
        anonymous.close()
    assert unauthorized.status_code == 401
    assert unauthorized.json()["error"]["code"] == "web.unauthorized"

    viewer = TestClient(env.app)
    try:
        _login(viewer, VIEWER)
        response = viewer.get("/api/profile")
    finally:
        viewer.close()

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user"]["email"] == VIEWER
    assert body["user"]["role"] == "viewer"
    assert body["permissions"] == VIEWER_PERMISSIONS
    assert "password_hash" not in response.text


def test_admin_profile_lists_every_permission(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.get("/api/profile")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user"]["email"] == ADMIN
    assert body["permissions"] == [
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


def test_update_profile_changes_name_language_and_audits(env: Env) -> None:
    admin_id = _seed_user(env)
    _login(env.client)

    response = env.client.put(
        "/api/profile",
        json={"name": "  Morgan  ", "language": "fr"},
        headers=_headers(env.client),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user"]["name"] == "Morgan"
    assert body["user"]["language"] == "fr"

    with env.factory() as db:
        user = db.get(User, admin_id)
        assert user is not None
        assert user.name == "Morgan"
        assert user.language == "fr"

    entries = _audit(env, "profile.update")
    assert len(entries) == 1
    assert entries[0].user_id == admin_id
    assert entries[0].details == {"fields": ["language", "name"]}


def test_viewer_can_update_own_profile(env: Env) -> None:
    _seed_user(env)
    _seed_user(env, VIEWER, "viewer")
    viewer = TestClient(env.app)
    try:
        _login(viewer, VIEWER)
        response = viewer.put(
            "/api/profile",
            json={"name": "Viewer Name", "language": "en"},
            headers=_headers(viewer),
        )
    finally:
        viewer.close()

    assert response.status_code == 200, response.text
    assert response.json()["user"]["name"] == "Viewer Name"


def test_update_profile_requires_csrf_and_valid_payload(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    no_csrf = env.client.put("/api/profile", json={"name": "Morgan", "language": "fr"})
    assert no_csrf.status_code == 403
    assert no_csrf.json()["error"]["code"] == "web.csrf_invalid"

    for payload in (
        {"name": "   ", "language": "fr"},
        {"name": "Morgan", "language": "de"},
        {"name": "x" * 121, "language": "en"},
        {"name": "Morgan"},
    ):
        response = env.client.put(
            "/api/profile",
            json=payload,
            headers=_headers(env.client),
        )
        assert response.status_code == 422, payload
        assert response.json()["error"]["code"] == "web.validation_error"


def test_password_rejects_wrong_current_short_and_identical(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    wrong = env.client.post(
        "/api/profile/password",
        json={"current_password": "not the password", "new_password": NEW_PASSWORD},
        headers=_headers(env.client),
    )
    assert wrong.status_code == 422
    assert wrong.json()["error"]["code"] == "web.validation_error"
    assert wrong.json()["error"]["params"]["field"] == "current_password"

    short = env.client.post(
        "/api/profile/password",
        json={"current_password": PASSWORD, "new_password": "short"},
        headers=_headers(env.client),
    )
    assert short.status_code == 422
    assert short.json()["error"]["params"]["field"] == "new_password"

    same = env.client.post(
        "/api/profile/password",
        json={"current_password": PASSWORD, "new_password": PASSWORD},
        headers=_headers(env.client),
    )
    assert same.status_code == 422
    assert same.json()["error"]["params"]["field"] == "new_password"


def test_password_requires_csrf(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.post(
        "/api/profile/password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "web.csrf_invalid"


def test_password_change_keeps_current_session_and_revokes_others(env: Env) -> None:
    user_id = _seed_user(env, must_change_password=True)
    first = TestClient(env.app)
    second = TestClient(env.app)
    try:
        _login(first)
        _login(second)

        response = first.post(
            "/api/profile/password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            headers=_headers(first),
        )

        assert response.status_code == 200, response.text
        assert response.json() == {"status": "ok"}

        with env.factory() as db:
            user = db.get(User, user_id)
            assert user is not None
            assert user.must_change_password is False
            assert verify_password(user.password_hash, NEW_PASSWORD)
            assert not verify_password(user.password_hash, PASSWORD)

        assert first.get("/api/profile").status_code == 200
        assert second.get("/api/profile").status_code == 401

        entries = _audit(env, "profile.password")
        assert len(entries) == 1
        assert entries[0].user_id == user_id
        assert entries[0].result == "success"
        assert entries[0].details == {}

        old_login = TestClient(env.app)
        try:
            refused = old_login.post(
                "/api/auth/login",
                json={"email": ADMIN, "password": PASSWORD},
            )
        finally:
            old_login.close()
        assert refused.status_code == 401
    finally:
        first.close()
        second.close()
