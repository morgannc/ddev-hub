"""Tests for the user-management endpoints and anti-lockout guards.

Every test runs against a temporary SQLite database with an injected
``get_db`` override. Authentication uses the real ``/api/auth/login`` route so
the session and CSRF cookies exercise the production path. No Docker, no ddev
and no agent socket is touched; no email is ever sent.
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

from hub_web.auth import (
    CSRF_COOKIE,
    CSRF_HEADER,
    SESSION_COOKIE,
    create_session,
    hash_password,
    hash_token,
    verify_password,
)
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings, get_db
from hub_web.main import create_app
from hub_web.models import AuditEntry, User
from hub_web.models import Session as LoginSession

PASSWORD = "correct horse battery"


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


def _seed(
    env: Env,
    *,
    email: str = "admin@example.com",
    role: str = "admin",
    active: bool = True,
) -> int:
    with env.factory() as db:
        user = User(
            email=email,
            name=email.split("@")[0],
            password_hash=hash_password(PASSWORD),
            role=role,
            language="en",
            active=active,
            must_change_password=False,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return int(user.id)


def _login(client: TestClient, email: str = "admin@example.com") -> TestClient:
    response = client.post(
        "/api/auth/login",
        json={"email": email, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return client


def _csrf(client: TestClient) -> str:
    token = client.cookies.get(CSRF_COOKIE)
    assert token
    return str(token)


def _mutation_headers(client: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: _csrf(client)}


def _fresh_client(env: Env) -> TestClient:
    return TestClient(env.app)


def _seed_target_session(env: Env, user_id: int) -> str:
    with env.factory() as db:
        user = db.get(User, user_id)
        assert user is not None
        record = create_session(
            db, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=7 * 24 * 3600
        )
        return record.token


def _session_revoked(env: Env, token: str) -> bool:
    with env.factory() as db:
        login = db.get(LoginSession, hash_token(token))
        assert login is not None
        return login.revoked_at is not None


def _audit(env: Env) -> list[AuditEntry]:
    with env.factory() as db:
        return list(db.scalars(select(AuditEntry).order_by(AuditEntry.id)).all())


def test_list_users_sorted_without_hash(env: Env) -> None:
    _seed(env)
    _seed(env, email="zeta@example.com")
    _seed(env, email="alpha@example.com", role="viewer")
    _login(env.client)

    response = env.client.get("/api/users")

    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["email"] for row in body] == [
        "admin@example.com",
        "alpha@example.com",
        "zeta@example.com",
    ]
    for row in body:
        assert set(row) == {
            "id",
            "email",
            "name",
            "role",
            "language",
            "active",
            "must_change_password",
            "created_at",
            "last_login_at",
        }
        assert "password_hash" not in row


def test_create_user_returns_temporary_password_once(env: Env) -> None:
    admin_id = _seed(env)
    _login(env.client)

    response = env.client.post(
        "/api/users",
        json={
            "email": "New.Viewer@Example.com",
            "name": "New Viewer",
            "role": "viewer",
            "language": "fr",
        },
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 201, response.text
    body = response.json()
    temporary_password = body["temporary_password"]
    assert isinstance(temporary_password, str)
    assert len(temporary_password) >= 12
    assert body["email"] == "new.viewer@example.com"
    assert body["name"] == "New Viewer"
    assert body["role"] == "viewer"
    assert body["language"] == "fr"
    assert body["active"] is True
    assert body["must_change_password"] is True
    assert body["last_login_at"] is None
    assert "password_hash" not in body

    with env.factory() as db:
        user = db.scalar(select(User).where(User.email == "new.viewer@example.com"))
        assert user is not None
        assert user.password_hash.startswith("$argon2id$")
        assert verify_password(user.password_hash, temporary_password) is True

    audits = [entry for entry in _audit(env) if entry.action == "user.create"]
    assert len(audits) == 1
    assert audits[0].action == "user.create"
    assert audits[0].target == "new.viewer@example.com"
    assert audits[0].user_id == admin_id
    assert audits[0].result == "success"
    assert temporary_password not in str(audits[0].details)


def test_create_duplicate_email_conflicts(env: Env) -> None:
    _seed(env)
    _login(env.client)
    payload = {"email": "admin@example.com", "name": "Duplicate"}

    response = env.client.post("/api/users", json=payload, headers=_mutation_headers(env.client))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "web.conflict"


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "not-an-email", "name": "X"},
        {"email": "ok@example.com", "name": ""},
        {"email": "ok@example.com", "name": "   "},
        {"email": "ok@example.com", "name": "X", "role": "superuser"},
        {"email": "ok@example.com", "name": "X", "language": "de"},
    ],
)
def test_create_validation_errors(env: Env, payload: dict[str, object]) -> None:
    _seed(env)
    _login(env.client)

    response = env.client.post("/api/users", json=payload, headers=_mutation_headers(env.client))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "web.validation_error"


def test_update_user_fields(env: Env) -> None:
    _seed(env)
    target_id = _seed(env, email="target@example.com", role="viewer")
    _login(env.client)

    response = env.client.put(
        f"/api/users/{target_id}",
        json={"name": "Renamed", "language": "fr", "active": True},
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["name"] == "Renamed"
    assert body["language"] == "fr"
    assert body["role"] == "viewer"
    assert body["active"] is True
    assert "password_hash" not in body

    audits = _audit(env)
    assert audits[-1].action == "user.update"
    assert audits[-1].target == "target@example.com"


def test_update_role_change_revokes_sessions(env: Env) -> None:
    _seed(env)
    target_id = _seed(env, email="target@example.com", role="viewer")
    token = _seed_target_session(env, target_id)
    _login(env.client)

    response = env.client.put(
        f"/api/users/{target_id}",
        json={"role": "admin"},
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 200, response.text
    assert response.json()["role"] == "admin"
    assert _session_revoked(env, token) is True


def test_update_deactivation_revokes_sessions(env: Env) -> None:
    _seed(env)
    target_id = _seed(env, email="target@example.com", role="viewer")
    token = _seed_target_session(env, target_id)
    _login(env.client)

    response = env.client.put(
        f"/api/users/{target_id}",
        json={"active": False},
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 200, response.text
    assert response.json()["active"] is False
    assert _session_revoked(env, token) is True


def test_reset_password_returns_temp_and_revokes_sessions(env: Env) -> None:
    _seed(env)
    target_id = _seed(env, email="target@example.com", role="viewer")
    token = _seed_target_session(env, target_id)
    _login(env.client)

    response = env.client.post(
        f"/api/users/{target_id}/reset-password",
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    temporary_password = body["temporary_password"]
    assert len(temporary_password) >= 12
    assert body["must_change_password"] is True
    assert "password_hash" not in body

    with env.factory() as db:
        user = db.get(User, target_id)
        assert user is not None
        assert user.must_change_password is True
        assert verify_password(user.password_hash, temporary_password) is True

    assert _session_revoked(env, token) is True
    assert any(entry.action == "user.reset_password" for entry in _audit(env))


def test_revoke_sessions(env: Env) -> None:
    _seed(env)
    target_id = _seed(env, email="target@example.com", role="viewer")
    token = _seed_target_session(env, target_id)
    _login(env.client)

    response = env.client.post(
        f"/api/users/{target_id}/revoke-sessions",
        headers=_mutation_headers(env.client),
    )

    assert response.status_code == 204
    assert response.content == b""
    assert _session_revoked(env, token) is True
    assert any(entry.action == "user.revoke_sessions" for entry in _audit(env))


def test_delete_user(env: Env) -> None:
    _seed(env)
    target_id = _seed(env, email="target@example.com", role="viewer")
    _seed_target_session(env, target_id)
    _login(env.client)

    response = env.client.delete(f"/api/users/{target_id}", headers=_mutation_headers(env.client))

    assert response.status_code == 204
    with env.factory() as db:
        assert db.get(User, target_id) is None
    audit = next(entry for entry in _audit(env) if entry.action == "user.delete")
    assert audit.target == "target@example.com"


@pytest.mark.parametrize("method", ["put", "delete"])
def test_unknown_user_returns_404(env: Env, method: str) -> None:
    _seed(env)
    _login(env.client)
    headers = _mutation_headers(env.client)

    if method == "put":
        response = env.client.put("/api/users/999", json={"name": "X"}, headers=headers)
    else:
        response = env.client.delete("/api/users/999", headers=headers)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "web.not_found"


@pytest.mark.parametrize(
    "path",
    ["/api/users/999/reset-password", "/api/users/999/revoke-sessions"],
)
def test_unknown_user_post_returns_404(env: Env, path: str) -> None:
    _seed(env)
    _login(env.client)

    response = env.client.post(path, headers=_mutation_headers(env.client))

    assert response.status_code == 404


def test_viewer_is_forbidden_everywhere(env: Env) -> None:
    _seed(env)
    viewer_id = _seed(env, email="viewer@example.com", role="viewer")
    _login(env.client, "viewer@example.com")
    headers = _mutation_headers(env.client)

    responses = [
        env.client.get("/api/users"),
        env.client.post(
            "/api/users", json={"email": "x@example.com", "name": "X"}, headers=headers
        ),
        env.client.put(f"/api/users/{viewer_id}", json={"name": "X"}, headers=headers),
        env.client.delete(f"/api/users/{viewer_id}", headers=headers),
        env.client.post(f"/api/users/{viewer_id}/reset-password", headers=headers),
        env.client.post(f"/api/users/{viewer_id}/revoke-sessions", headers=headers),
    ]

    assert [response.status_code for response in responses] == [403] * 6
    assert all(r.json()["error"]["code"] == "web.forbidden" for r in responses)


def test_anonymous_is_unauthorized(env: Env) -> None:
    _seed(env)
    client = _fresh_client(env)
    try:
        responses = [
            client.get("/api/users"),
            client.post("/api/users", json={"email": "x@example.com", "name": "X"}),
            client.delete("/api/users/1"),
        ]
    finally:
        client.close()

    assert [response.status_code for response in responses] == [401, 401, 401]
    assert all(r.json()["error"]["code"] == "web.unauthorized" for r in responses)


def test_mutation_without_csrf_header_is_forbidden(env: Env) -> None:
    _seed(env)
    _login(env.client)

    create = env.client.post("/api/users", json={"email": "x@example.com", "name": "X"})
    delete = env.client.delete("/api/users/1")

    assert create.status_code == 403
    assert create.json()["error"]["code"] == "web.csrf_invalid"
    assert delete.status_code == 403


def test_admin_cannot_demote_deactivate_or_delete_self(env: Env) -> None:
    admin_id = _seed(env)
    _login(env.client)
    headers = _mutation_headers(env.client)

    demote = env.client.put(f"/api/users/{admin_id}", json={"role": "viewer"}, headers=headers)
    deactivate = env.client.put(f"/api/users/{admin_id}", json={"active": False}, headers=headers)
    delete = env.client.delete(f"/api/users/{admin_id}", headers=headers)

    assert demote.status_code == 409
    assert deactivate.status_code == 409
    assert delete.status_code == 409
    assert all(
        response.json()["error"]["code"] == "web.conflict"
        for response in (demote, deactivate, delete)
    )


def test_last_admin_cannot_be_removed(env: Env) -> None:
    _seed(env)
    _login(env.client)
    with env.factory() as db:
        assert db.scalar(select(User).where(User.role == "admin")) is not None

    response = env.client.put(
        "/api/users/1", json={"active": False}, headers=_mutation_headers(env.client)
    )

    assert response.status_code == 409
    with env.factory() as db:
        admin = db.get(User, 1)
        assert admin is not None
        assert admin.active is True
        assert admin.role == "admin"


def test_two_admins_one_may_remove_the_other(env: Env) -> None:
    _seed(env)
    other_id = _seed(env, email="other-admin@example.com", role="admin")
    _login(env.client)

    response = env.client.delete(f"/api/users/{other_id}", headers=_mutation_headers(env.client))

    assert response.status_code == 204
    with env.factory() as db:
        assert db.get(User, other_id) is None


def test_csrf_cookie_is_present_after_login(env: Env) -> None:
    _seed(env)
    _login(env.client)

    assert env.client.cookies.get(SESSION_COOKIE)
    assert env.client.cookies.get(CSRF_COOKIE)
