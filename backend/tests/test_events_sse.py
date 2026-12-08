"""Tests for the ``GET /api/events`` SSE route.

Every stream test injects ``FakeLiveState`` and ``FakeClient``: no agent socket
is opened and no real event source is followed. Flow tests override
``get_current_user`` with an in-memory user; authentication tests use a
temporary SQLite database and a real session cookie.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from hub_web.agent_client import AgentClient
from hub_web.auth import SESSION_COOKIE, create_session
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings, get_db
from hub_web.dependencies import get_current_user
from hub_web.main import create_app
from hub_web.models import Session as LoginSession
from hub_web.models import User
from hub_web.routes import stream as stream_module
from hub_web.routes.events import sse_events
from hub_web.state import LiveState

Payload = dict[str, object]


class FakeClient:
    """Minimal stand-in for :class:`AgentClient`."""

    async def health(self) -> bool:
        return True

    async def close(self) -> None:
        return None


class FakeLiveState:
    """Record subscriptions and yield a fixed event sequence."""

    def __init__(self, events: list[tuple[int, Payload]], *, infinite: bool = False) -> None:
        self.events = events
        self.infinite = infinite
        self.received: list[int | None] = []
        self.unsubscribed = 0

    async def subscribe(
        self, last_event_id: int | None = None
    ) -> AsyncIterator[tuple[int, Payload]]:
        self.received.append(last_event_id)
        try:
            for event_id, payload in self.events:
                yield event_id, payload
            if self.infinite:
                while True:
                    await asyncio.sleep(0)
        finally:
            self.unsubscribed += 1


class PacedLiveState(FakeLiveState):
    """Yield a bounded, paced event stream so a revoked stream can be observed."""

    def __init__(self, *, count: int = 200, delay: float = 0.01) -> None:
        super().__init__([], infinite=False)
        self.count = count
        self.delay = delay
        self.completed = False

    async def subscribe(
        self, last_event_id: int | None = None
    ) -> AsyncIterator[tuple[int, Payload]]:
        self.received.append(last_event_id)
        try:
            for index in range(self.count):
                yield index, {"type": "heartbeat", "index": index}
                await asyncio.sleep(self.delay)
            self.completed = True
        finally:
            self.unsubscribed += 1


def _events() -> list[tuple[int, Payload]]:
    return [
        (1, {"type": "project.updated", "project": {"name": "hub-e2e"}}),
        (2, {"type": "metrics.host", "metrics": {"cpu_percent": 1.5}}),
    ]


def _fake_user(role: str = "admin") -> User:
    return User(
        email="user@example.com",
        name="User",
        password_hash="hash",
        role=role,
        language="en",
        active=True,
        must_change_password=False,
    )


def _app(fake_state: FakeLiveState | None, user: User | None = None) -> TestClient:
    application = create_app(
        Settings(),
        agent_client=cast("AgentClient", FakeClient()),
        live_state=cast("LiveState | None", fake_state),
    )
    fake_user = _fake_user() if user is None else user
    application.dependency_overrides[get_current_user] = lambda: fake_user
    return TestClient(application)


def _db_client(
    tmp_path: Path, fake_state: FakeLiveState | None
) -> tuple[TestClient, Engine, sessionmaker[DbSession]]:
    """Build a client backed by a temporary SQLite database and real sessions."""
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        session_ttl_seconds=3600,
    )
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory: sessionmaker[DbSession] = sessionmaker(bind=engine, expire_on_commit=False)
    application = create_app(
        settings,
        agent_client=cast("AgentClient", FakeClient()),
        live_state=cast("LiveState | None", fake_state),
    )

    def override_db() -> Iterator[DbSession]:
        session = factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = override_db
    return TestClient(application), engine, factory


async def test_sse_events_frames_payloads_and_propagates_last_id() -> None:
    fake = FakeLiveState(_events())

    frames = [frame async for frame in sse_events(cast("LiveState", fake), 41)]

    assert fake.received == [41]
    assert [frame["id"] for frame in frames] == ["1", "2"]
    assert [frame["event"] for frame in frames] == ["project.updated", "metrics.host"]
    for frame in frames:
        assert set(frame) == {"id", "event", "data"}
        json.loads(frame["data"])
    assert fake.unsubscribed == 1


async def test_sse_events_closes_iterator_without_leaking_subscriber() -> None:
    fake = FakeLiveState([(7, {"type": "heartbeat"})], infinite=True)

    stream = sse_events(cast("LiveState", fake), None)
    frame = await anext(stream)
    assert frame["id"] == "7"
    assert frame["event"] == "heartbeat"
    assert fake.unsubscribed == 0

    await cast("AsyncGenerator[dict[str, str], None]", stream).aclose()

    assert fake.unsubscribed == 1


def test_events_route_streams_sse() -> None:
    fake = FakeLiveState(_events())

    with _app(fake).stream("GET", "/api/events") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())

    assert "event: project.updated" in body
    assert "data:" in body
    assert fake.received == [None]
    assert fake.unsubscribed == 1


def test_events_route_propagates_last_event_id_header() -> None:
    fake = FakeLiveState(_events())

    with _app(fake).stream("GET", "/api/events", headers={"Last-Event-ID": "41"}) as response:
        assert response.status_code == 200
        body = "".join(response.iter_text())

    assert fake.received == [41]
    assert "id: 1" in body


def test_events_route_ignores_invalid_last_event_id() -> None:
    fake = FakeLiveState(_events())

    with _app(fake).stream("GET", "/api/events", headers={"Last-Event-ID": "nope"}) as response:
        assert response.status_code == 200
        body = "".join(response.iter_text())

    assert fake.received == [None]
    assert "event:" in body


def test_events_route_without_live_state_returns_503() -> None:
    response = _app(None).get("/api/events")

    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "web.not_ready",
            "message": "live state not ready",
            "params": {},
        }
    }


def test_events_route_without_session_returns_401(tmp_path: Path) -> None:
    client, engine, _factory = _db_client(tmp_path, FakeLiveState(_events()))
    try:
        response = client.get("/api/events")
    finally:
        engine.dispose()

    assert response.status_code == 401
    assert response.json() == {
        "error": {
            "code": "web.unauthorized",
            "message": "authentication required",
            "params": {},
        }
    }


def test_events_route_rejects_invalid_session_cookie(tmp_path: Path) -> None:
    client, engine, _factory = _db_client(tmp_path, FakeLiveState(_events()))
    client.cookies.set(SESSION_COOKIE, "not-a-real-token")
    try:
        response = client.get("/api/events")
    finally:
        engine.dispose()

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "web.unauthorized"


def test_events_route_rejects_expired_session(tmp_path: Path) -> None:
    client, engine, factory = _db_client(tmp_path, FakeLiveState(_events()))
    try:
        with factory() as db:
            user = User(
                email="user@example.com",
                name="User",
                password_hash="hash",
                role="admin",
                language="en",
                active=True,
                must_change_password=False,
            )
            db.add(user)
            db.commit()
            record = create_session(
                db, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=7 * 24 * 3600
            )
            row = db.get(LoginSession, record.token_hash)
            assert row is not None
            row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()

        client.cookies.set(SESSION_COOKIE, record.token)
        response = client.get("/api/events")
    finally:
        engine.dispose()

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "web.unauthorized"


def test_events_route_allows_authenticated_viewer(tmp_path: Path) -> None:
    fake = FakeLiveState(_events())
    client, engine, factory = _db_client(tmp_path, fake)
    try:
        with factory() as db:
            viewer = User(
                email="viewer@example.com",
                name="Viewer",
                password_hash="hash",
                role="viewer",
                language="en",
                active=True,
                must_change_password=False,
            )
            db.add(viewer)
            db.commit()
            record = create_session(
                db, viewer, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=7 * 24 * 3600
            )

        client.cookies.set(SESSION_COOKIE, record.token)
        with client.stream("GET", "/api/events") as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            body = "".join(response.iter_text())
    finally:
        engine.dispose()

    assert "event: project.updated" in body
    assert fake.received == [None]
    assert fake.unsubscribed == 1


def test_events_stream_closes_when_session_is_revoked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stream_module, "SESSION_REVALIDATE_SECONDS", 0.1)
    fake = PacedLiveState(count=200, delay=0.01)
    client, engine, factory = _db_client(tmp_path, fake)
    try:
        with factory() as db:
            user = User(
                email="user@example.com",
                name="User",
                password_hash="hash",
                role="admin",
                language="en",
                active=True,
                must_change_password=False,
            )
            db.add(user)
            db.commit()
            record = create_session(
                db, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=7 * 24 * 3600
            )

        client.cookies.set(SESSION_COOKIE, record.token)
        started = time.monotonic()
        with client.stream("GET", "/api/events") as response:
            assert response.status_code == 200
            with factory() as db:
                row = db.get(LoginSession, record.token_hash)
                assert row is not None
                row.revoked_at = datetime.now(UTC)
                db.commit()
            body = "".join(response.iter_text())
        elapsed = time.monotonic() - started
    finally:
        engine.dispose()

    assert fake.completed is False
    assert fake.unsubscribed == 1
    assert body.count("event: heartbeat") < fake.count
    assert elapsed < 1.5
