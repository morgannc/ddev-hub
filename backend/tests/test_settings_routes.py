"""Tests for the settings and discovery-rescan routes.

Every test uses a temporary SQLite database, a fake ``LiveState`` and a fake
agent client: no Docker, no ddev, no Unix socket and no real project action is
ever touched. Authentication goes through the real login route so cookies and
CSRF exercise the production path.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from hub_web.agent_client import AgentClient, AgentUnavailable
from hub_web.auth import CSRF_COOKIE, CSRF_HEADER, hash_password
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings, get_db
from hub_web.main import create_app
from hub_web.models import AuditEntry, Setting, User
from hub_web.settings_store import EXCLUDED_PROJECTS_KEY
from hub_web.state import LiveState

PASSWORD = "correct horse battery"
ADMIN = "admin@example.com"
VIEWER = "viewer@example.com"


class FakeLiveState:
    """Record the exclusions pushed by the settings route."""

    def __init__(self) -> None:
        self.excluded: set[str] = set()
        self.calls: list[set[str]] = []

    def set_excluded_projects(self, names: object) -> None:
        self.excluded = set(cast("set[str]", names))
        self.calls.append(set(self.excluded))


class FakeAgentClient:
    """A rescan endpoint that succeeds or raises ``AgentUnavailable``."""

    def __init__(self) -> None:
        self.rescan_calls = 0
        self.rescan_error: Exception | None = None

    async def rescan(self) -> dict[str, object]:
        self.rescan_calls += 1
        if self.rescan_error is not None:
            raise self.rescan_error
        return {"projects": 3}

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


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[Env]:
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        session_ttl_seconds=3600,
        allowed_ips="",
        public_url="https://hub.example.com",
        cookie_secure=False,
    )
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)
    state = FakeLiveState()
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


def _csrf(client: TestClient) -> str:
    token = client.cookies.get(CSRF_COOKIE)
    assert token
    return str(token)


def _headers(client: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: _csrf(client)}


def _seed_setting(env: Env, names: list[str]) -> None:
    with env.factory() as db:
        db.add(Setting(key=EXCLUDED_PROJECTS_KEY, value=names))
        db.commit()


def _stored(env: Env) -> object:
    with env.factory() as db:
        row = db.get(Setting, EXCLUDED_PROJECTS_KEY)
        return row.value if row is not None else None


def _audit(env: Env, action: str) -> list[AuditEntry]:
    with env.factory() as db:
        return list(
            db.scalars(
                select(AuditEntry).where(AuditEntry.action == action).order_by(AuditEntry.id)
            )
        )


def test_get_settings_admin_returns_sorted_exclusions(env: Env) -> None:
    _seed_user(env)
    _seed_setting(env, ["zeta", "alpha"])
    _login(env.client)

    response = env.client.get("/api/settings")

    assert response.status_code == 200, response.text
    assert response.json() == {"excluded_projects": ["alpha", "zeta"]}


def test_put_settings_persists_applies_live_state_and_audits(env: Env) -> None:
    admin_id = _seed_user(env)
    _login(env.client)

    response = env.client.put(
        "/api/settings",
        json={"excluded_projects": ["zeta", "alpha"]},
        headers=_headers(env.client),
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"excluded_projects": ["alpha", "zeta"]}
    assert env.state.calls == [{"alpha", "zeta"}]
    assert _stored(env) == ["alpha", "zeta"]
    assert env.client.get("/api/settings").json() == {"excluded_projects": ["alpha", "zeta"]}
    entries = _audit(env, "settings.update")
    assert len(entries) == 1
    assert entries[0].user_id == admin_id
    assert entries[0].result == "success"
    assert entries[0].details == {"excluded_projects": ["alpha", "zeta"], "count": 2}


def test_settings_requires_admin_permission(env: Env) -> None:
    _seed_user(env)
    _seed_user(env, VIEWER, "viewer")
    viewer = TestClient(env.app)
    try:
        _login(viewer, VIEWER)
        get_response = viewer.get("/api/settings")
        put_response = viewer.put(
            "/api/settings",
            json={"excluded_projects": []},
            headers=_headers(viewer),
        )
    finally:
        viewer.close()

    assert get_response.status_code == 403
    assert get_response.json()["error"]["code"] == "web.forbidden"
    assert put_response.status_code == 403
    assert put_response.json()["error"]["code"] == "web.forbidden"
    assert env.state.calls == []


def test_put_settings_requires_csrf(env: Env) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.put("/api/settings", json={"excluded_projects": []})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "web.csrf_invalid"
    assert env.state.calls == []


@pytest.mark.parametrize(
    "names",
    [
        ["bad name"],
        ["-leading"],
        [""],
        ["alpha", "alpha"],
        [f"project-{index}" for index in range(101)],
    ],
)
def test_put_settings_rejects_invalid_payload(env: Env, names: list[str]) -> None:
    _seed_user(env)
    _login(env.client)

    response = env.client.put(
        "/api/settings",
        json={"excluded_projects": names},
        headers=_headers(env.client),
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "web.validation_error"
    assert env.state.calls == []


def test_rescan_success_audits_discovery(env: Env) -> None:
    admin_id = _seed_user(env)
    _login(env.client)

    response = env.client.post("/api/discovery/rescan", headers=_headers(env.client))

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "ok"}
    assert env.agent.rescan_calls == 1
    entries = _audit(env, "discovery.rescan")
    assert len(entries) == 1
    assert entries[0].user_id == admin_id
    assert entries[0].result == "success"


def test_rescan_agent_down_is_502_and_audited(env: Env) -> None:
    _seed_user(env)
    env.agent.rescan_error = AgentUnavailable("agent unavailable")
    _login(env.client)

    response = env.client.post("/api/discovery/rescan", headers=_headers(env.client))

    assert response.status_code == 502, response.text
    assert response.json()["error"]["code"] == "web.agent_unavailable"
    assert env.agent.rescan_calls == 1
    entries = _audit(env, "discovery.rescan")
    assert len(entries) == 1
    assert entries[0].result == "failure"
    assert entries[0].details == {"reason": "agent_unavailable"}


def test_rescan_requires_admin_and_csrf(env: Env) -> None:
    _seed_user(env)
    _seed_user(env, VIEWER, "viewer")
    viewer = TestClient(env.app)
    try:
        _login(viewer, VIEWER)
        forbidden = viewer.post("/api/discovery/rescan", headers=_headers(viewer))
    finally:
        viewer.close()
    assert forbidden.status_code == 403

    admin = TestClient(env.app)
    try:
        _login(admin)
        no_csrf = admin.post("/api/discovery/rescan")
    finally:
        admin.close()
    assert no_csrf.status_code == 403
    assert env.agent.rescan_calls == 0


def test_put_settings_database_failure_is_500_and_not_silent(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_user(env)
    _login(env.client)

    def broken_engine(settings: Settings) -> None:
        del settings
        raise RuntimeError("database is down")

    monkeypatch.setattr(
        "hub_web.settings_store.create_engine_from_settings",
        broken_engine,
    )

    response = env.client.put(
        "/api/settings",
        json={"excluded_projects": ["alpha"]},
        headers=_headers(env.client),
    )

    assert response.status_code == 500, response.text
    assert response.json()["error"]["code"] == "web.internal_error"
    assert env.state.calls == []
    assert _audit(env, "settings.update") == []
