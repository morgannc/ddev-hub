"""Fixed role matrix and permission dependency tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from hub_web.auth import (
    PERMISSIONS,
    SESSION_COOKIE,
    LoginRateLimiter,
    create_session,
    has_permission,
    role_permissions,
)
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings, get_db
from hub_web.dependencies import (
    client_ip,
    get_rate_limiter,
    require_admin,
    require_permission,
)
from hub_web.errors import ApiError, error_response
from hub_web.models import User


@pytest.fixture()
def factory(tmp_path: Path) -> Iterator[tuple[sessionmaker[Session], Settings]]:
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'hub.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    session_factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield session_factory, settings
    finally:
        engine.dispose()


def _create_user(factory: sessionmaker[Session], email: str, role: str) -> tuple[int, str]:
    with factory() as session:
        user = User(email=email, name=email, password_hash="hash", role=role)
        session.add(user)
        session.commit()
        record = create_session(
            session, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=7 * 24 * 3600
        )
        return user.id, record.token


def _build_app(factory: sessionmaker[Session], settings: Settings) -> FastAPI:
    app = FastAPI()
    app.state.settings = settings
    app.state.login_rate_limiter = LoginRateLimiter()

    def override_db() -> Iterator[Session]:
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db

    @app.exception_handler(ApiError)
    async def api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc.status_code, exc.code, exc.message, exc.params)

    @app.get("/manage")
    def manage(
        user: Annotated[User, Depends(require_permission("users.manage"))],
    ) -> dict[str, str]:
        return {"email": user.email}

    @app.get("/admin")
    def admin(user: Annotated[User, Depends(require_admin)]) -> dict[str, str]:
        return {"email": user.email}

    @app.get("/limiter")
    def limiter(request: Request) -> dict[str, object]:
        instance = get_rate_limiter(request)
        return {"same": instance is request.app.state.login_rate_limiter, "ip": client_ip(request)}

    return app


def test_permission_matrix() -> None:
    assert list(PERMISSIONS) == [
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
    assert len(PERMISSIONS) == 9
    assert role_permissions("admin") == frozenset(PERMISSIONS)
    assert len(role_permissions("admin")) == 9
    assert role_permissions("viewer") == frozenset(
        {"projects.view", "projects.logs", "projects.control", "jobs.view"}
    )
    assert len(role_permissions("viewer")) == 4
    assert role_permissions("unknown") == frozenset()


def test_has_permission() -> None:
    assert has_permission("admin", "users.manage") is True
    assert has_permission("viewer", "users.manage") is False
    assert has_permission("viewer", "projects.control") is True
    assert has_permission("viewer", "projects.meta") is False


def test_require_permission_unknown_raises() -> None:
    with pytest.raises(ValueError):
        require_permission("projects.teleport")


def test_require_permission_viewer_forbidden(
    factory: tuple[sessionmaker[Session], Settings],
) -> None:
    session_factory, settings = factory
    _user_id, token = _create_user(session_factory, "viewer@example.com", "viewer")
    client = TestClient(_build_app(session_factory, settings))
    client.cookies.set(SESSION_COOKIE, token)

    response = client.get("/manage")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "web.forbidden"


def test_require_permission_without_session_is_unauthorized(
    factory: tuple[sessionmaker[Session], Settings],
) -> None:
    session_factory, settings = factory
    client = TestClient(_build_app(session_factory, settings))

    response = client.get("/manage")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "web.unauthorized"


def test_require_permission_admin_allowed(factory: tuple[sessionmaker[Session], Settings]) -> None:
    session_factory, settings = factory
    _user_id, token = _create_user(session_factory, "admin@example.com", "admin")
    client = TestClient(_build_app(session_factory, settings))
    client.cookies.set(SESSION_COOKIE, token)

    manage = client.get("/manage")
    admin = client.get("/admin")

    assert manage.status_code == 200
    assert admin.status_code == 200


def test_require_admin_forbidden_for_viewer(
    factory: tuple[sessionmaker[Session], Settings],
) -> None:
    session_factory, settings = factory
    _user_id, token = _create_user(session_factory, "viewer@example.com", "viewer")
    client = TestClient(_build_app(session_factory, settings))
    client.cookies.set(SESSION_COOKIE, token)

    response = client.get("/admin")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "web.forbidden"


def test_rate_limiter_dependency_reuses_app_instance_and_client_ip(
    factory: tuple[sessionmaker[Session], Settings],
) -> None:
    session_factory, settings = factory
    client = TestClient(_build_app(session_factory, settings))

    response = client.get("/limiter", headers={"X-Real-IP": "198.51.100.9"})

    assert response.status_code == 200
    assert response.json() == {"same": True, "ip": "198.51.100.9"}


_DAEMON_SCRIPT = Path(__file__).resolve().parents[2] / ".ddev" / "scripts" / "hub-api-daemon.sh"


def test_hub_api_daemon_applies_restrictive_permissions() -> None:
    """Guards the SQLite and job-log permissions against regressions (audit T02)."""
    text = _DAEMON_SCRIPT.read_text(encoding="utf-8")

    assert "umask 077" in text
    assert "chmod 0700" in text
    assert "chmod 0600" in text
    assert "umask 000" not in text
    assert "0777" not in text
    assert "0666" not in text
