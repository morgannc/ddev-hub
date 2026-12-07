"""End-to-end tests for the auth routes on a temporary SQLite database.

Every test uses an in-process FastAPI app with a temporary SQLite file, an
injected ``get_db`` override and fake agent/live-state objects. No Docker, no
ddev and no real Unix socket is touched.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from hub_web.agent_client import AgentClient
from hub_web.auth import (
    CSRF_COOKIE,
    CSRF_HEADER,
    SESSION_COOKIE,
    create_session,
    hash_password,
    hash_token,
)
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings, get_db
from hub_web.main import create_app
from hub_web.models import Session as LoginSession
from hub_web.models import User
from hub_web.state import LiveState

PASSWORD = "correct horse battery"
ADMIN_PERMISSIONS = [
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
VIEWER_PERMISSIONS = ["projects.view", "projects.logs", "projects.control", "jobs.view"]


class FakeAgent:
    """Minimal stand-in for :class:`AgentClient`; never touches a socket."""

    async def health(self) -> bool:
        return True

    async def close(self) -> None:
        return None


class FakeState:
    """Placeholder injected as ``live_state``; unused outside the lifespan."""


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
    )
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)
    application = create_app(
        settings,
        agent_client=cast("AgentClient", FakeAgent()),
        live_state=cast("LiveState", FakeState()),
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
        yield Env(app=application, client=client, factory=factory)
    finally:
        client.close()
        engine.dispose()


def _seed(
    env: Env,
    *,
    email: str = "admin@example.com",
    password: str = PASSWORD,
    role: str = "admin",
    active: bool = True,
    must_change_password: bool = False,
) -> int:
    with env.factory() as db:
        user = User(
            email=email.lower(),
            name=email.split("@")[0],
            password_hash=hash_password(password),
            role=role,
            language="en",
            active=active,
            must_change_password=must_change_password,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return int(user.id)


def _login(
    env: Env,
    email: str = "admin@example.com",
    password: str = PASSWORD,
    headers: dict[str, str] | None = None,
) -> TestClient:
    response = env.client.post(
        "/api/auth/login",
        json={"email": email, "password": password},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return env.client


def _set_cookie_header(response: httpx.Response, name: str) -> str:
    headers = response.headers.get_list("set-cookie")
    return next(header for header in headers if header.startswith(f"{name}="))


def test_login_success_sets_cookies_and_payload(env: Env) -> None:
    _seed(env, must_change_password=True)

    response = env.client.post(
        "/api/auth/login",
        json={"email": "  Admin@Example.COM ", "password": PASSWORD},
    )

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "user",
        "role",
        "permissions",
        "must_change_password",
        "has_admin",
        "default_language",
    }
    assert "csrf_token" not in body
    assert body["user"] == {
        "id": 1,
        "email": "admin@example.com",
        "name": "admin",
        "role": "admin",
        "language": "en",
        "active": True,
        "must_change_password": True,
    }
    assert body["role"] == "admin"
    assert body["permissions"] == ADMIN_PERMISSIONS
    assert body["must_change_password"] is True
    assert body["has_admin"] is True
    assert body["default_language"] == "en"
    assert response.headers["cache-control"] == "no-store"

    cookies = response.headers.get_list("set-cookie")
    assert len(cookies) == 2
    session_cookie = _set_cookie_header(response, SESSION_COOKIE)
    csrf_cookie = _set_cookie_header(response, CSRF_COOKIE)
    lowered_session = session_cookie.lower()
    assert "httponly" in lowered_session
    assert "samesite=strict" in lowered_session
    assert "path=/" in lowered_session
    assert "max-age=3600" in lowered_session
    assert "httponly" not in csrf_cookie.lower()
    assert "samesite=strict" in csrf_cookie.lower()
    assert "max-age=3600" in csrf_cookie.lower()

    with env.factory() as db:
        user = db.scalar(select(User).where(User.email == "admin@example.com"))
        assert user is not None
        assert user.last_login_at is not None


def test_login_failures_share_one_message_and_set_no_cookie(env: Env) -> None:
    _seed(env)
    _seed(env, email="inactive@example.com", active=False)

    cases = [
        ("admin@example.com", "wrong password"),
        ("nobody@example.com", PASSWORD),
        ("inactive@example.com", PASSWORD),
    ]
    for email, password in cases:
        response = env.client.post("/api/auth/login", json={"email": email, "password": password})
        assert response.status_code == 401
        assert response.json() == {
            "error": {
                "code": "web.invalid_credentials",
                "message": "invalid credentials",
                "params": {},
            }
        }
        assert "set-cookie" not in response.headers


def test_rate_limit_five_failures_then_429_with_retry_after(env: Env) -> None:
    _seed(env)
    headers = {"X-Real-IP": "203.0.113.7"}

    for _ in range(5):
        response = env.client.post(
            "/api/auth/login",
            json={"email": "admin@example.com", "password": "wrong"},
            headers=headers,
        )
        assert response.status_code == 401

    blocked = env.client.post(
        "/api/auth/login",
        json={"email": "ADMIN@example.com", "password": PASSWORD},
        headers=headers,
    )

    assert blocked.status_code == 429
    assert blocked.headers["retry-after"] == "900"
    assert blocked.json()["error"]["code"] == "web.rate_limited"
    assert "set-cookie" not in blocked.headers


def test_rate_limit_resets_after_success(env: Env) -> None:
    _seed(env)
    headers = {"X-Real-IP": "203.0.113.8"}
    key = "203.0.113.8|admin@example.com"

    for _ in range(4):
        response = env.client.post(
            "/api/auth/login",
            json={"email": "admin@example.com", "password": "wrong"},
            headers=headers,
        )
        assert response.status_code == 401

    _login(env, headers=headers)
    assert env.app.state.login_rate_limiter.allow(key) is True

    for _ in range(5):
        response = env.client.post(
            "/api/auth/login",
            json={"email": "admin@example.com", "password": "wrong"},
            headers=headers,
        )
        assert response.status_code == 401
    blocked = env.client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": "wrong"},
        headers=headers,
    )
    assert blocked.status_code == 429


def test_rate_limit_keys_are_independent(env: Env) -> None:
    _seed(env, email="a@example.com")
    _seed(env, email="b@example.com")

    for _ in range(5):
        env.client.post(
            "/api/auth/login",
            json={"email": "a@example.com", "password": "wrong"},
            headers={"X-Real-IP": "198.51.100.1"},
        )

    same_pair = env.client.post(
        "/api/auth/login",
        json={"email": "a@example.com", "password": "wrong"},
        headers={"X-Real-IP": "198.51.100.1"},
    )
    other_email = env.client.post(
        "/api/auth/login",
        json={"email": "b@example.com", "password": "wrong"},
        headers={"X-Real-IP": "198.51.100.1"},
    )
    other_ip = env.client.post(
        "/api/auth/login",
        json={"email": "a@example.com", "password": "wrong"},
        headers={"X-Real-IP": "198.51.100.2"},
    )

    assert same_pair.status_code == 429
    assert other_email.status_code == 401
    assert other_ip.status_code == 401


def test_login_viewer_without_admin(env: Env) -> None:
    _seed(env, email="viewer@example.com", role="viewer")

    response = env.client.post(
        "/api/auth/login",
        json={"email": "viewer@example.com", "password": PASSWORD},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["role"] == "viewer"
    assert body["permissions"] == VIEWER_PERMISSIONS
    assert body["has_admin"] is False


def test_me_anonymous_reports_has_admin(env: Env) -> None:
    _seed(env, active=False)

    response = env.client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json() == {
        "user": None,
        "role": None,
        "permissions": [],
        "must_change_password": False,
        "has_admin": True,
        "default_language": "en",
    }
    assert response.headers["cache-control"] == "no-store"


def test_me_with_session_returns_user_and_permissions(env: Env) -> None:
    _seed(env, email="viewer@example.com", role="viewer")
    _seed(env, email="admin@example.com")
    _login(env, email="viewer@example.com")

    response = env.client.get("/api/auth/me")

    assert response.status_code == 200
    body = response.json()
    assert body["user"]["email"] == "viewer@example.com"
    assert body["role"] == "viewer"
    assert body["permissions"] == VIEWER_PERMISSIONS
    assert body["must_change_password"] is False
    assert body["has_admin"] is True
    assert body["default_language"] == "en"
    assert response.headers["cache-control"] == "no-store"


def test_identity_reports_configured_default_language(env: Env) -> None:
    _seed(env)
    env.app.state.settings.default_language = "fr"

    login = env.client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": PASSWORD},
    )
    me = env.client.get("/api/auth/me")

    assert login.status_code == 200
    assert login.json()["default_language"] == "fr"
    assert me.status_code == 200
    assert me.json()["default_language"] == "fr"


def test_me_with_invalid_cookie_is_anonymous(env: Env) -> None:
    _seed(env)
    env.client.cookies.set(SESSION_COOKIE, "not-a-real-token")

    response = env.client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json()["user"] is None
    assert response.json()["has_admin"] is True


def test_me_with_expired_cookie_is_anonymous(env: Env) -> None:
    with env.factory() as db:
        user = User(
            email="admin@example.com",
            name="admin",
            password_hash=hash_password(PASSWORD),
            role="admin",
            language="en",
            active=True,
            must_change_password=False,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        record = create_session(db, user, ip="127.0.0.1", user_agent="pytest", ttl_seconds=3600)
        stored = db.get(LoginSession, record.token_hash)
        assert stored is not None
        stored.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()

    env.client.cookies.set(SESSION_COOKIE, record.token)

    response = env.client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json()["user"] is None


def test_logout_without_session_is_401(env: Env) -> None:
    response = env.client.post("/api/auth/logout", headers={CSRF_HEADER: "anything"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "web.unauthorized"


def test_logout_without_csrf_header_is_403(env: Env) -> None:
    _seed(env)
    _login(env)

    response = env.client.post("/api/auth/logout")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "web.csrf_invalid"

    with env.factory() as db:
        stored = db.scalar(select(LoginSession))
        assert stored is not None
        assert stored.revoked_at is None


def test_logout_revokes_session_and_clears_cookies(env: Env) -> None:
    _seed(env)
    _login(env)
    token = env.client.cookies.get(SESSION_COOKIE)
    assert token is not None
    csrf = env.client.cookies.get(CSRF_COOKIE)
    assert csrf is not None

    response = env.client.post("/api/auth/logout", headers={CSRF_HEADER: csrf})

    assert response.status_code == 204
    assert response.content == b""
    cookies = response.headers.get_list("set-cookie")
    assert len(cookies) == 2
    for header in cookies:
        assert "max-age=0" in header.lower()

    with env.factory() as db:
        stored = db.get(LoginSession, hash_token(token))
        assert stored is not None
        assert stored.revoked_at is not None

    assert env.client.cookies.get(SESSION_COOKIE) is None
    assert env.client.cookies.get(CSRF_COOKIE) is None


def test_login_validation_errors(env: Env) -> None:
    missing = env.client.post("/api/auth/login", json={})
    assert missing.status_code == 422
    assert missing.json()["error"]["code"] == "web.validation_error"

    too_long_email = env.client.post(
        "/api/auth/login",
        json={"email": f"{'a' * 250}@example.com", "password": PASSWORD},
    )
    assert too_long_email.status_code == 422
    assert too_long_email.json()["error"]["code"] == "web.validation_error"

    too_long_password = env.client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": "x" * 1025},
    )
    assert too_long_password.status_code == 422


def test_cookie_secure_follows_forwarded_proto(env: Env) -> None:
    _seed(env)

    secure = env.client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": PASSWORD},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert secure.status_code == 200
    for name in (SESSION_COOKIE, CSRF_COOKIE):
        assert "secure" in _set_cookie_header(secure, name).lower()

    plain = env.client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": PASSWORD},
    )
    assert plain.status_code == 200
    for name in (SESSION_COOKIE, CSRF_COOKIE):
        assert "secure" not in _set_cookie_header(plain, name).lower()
