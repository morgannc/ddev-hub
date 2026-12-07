"""Tests for the public ``/api/health`` route with an injected fake client.

No real Unix socket is opened: the agent client is replaced by ``FakeClient``.
"""

from __future__ import annotations

from typing import cast

from fastapi.testclient import TestClient

from hub_web.agent_client import AgentClient
from hub_web.config import Settings
from hub_web.main import create_app


class FakeClient:
    """Minimal stand-in for :class:`AgentClient` used by the health route."""

    def __init__(self, healthy: bool = True, *, fail: bool = False) -> None:
        self.healthy = healthy
        self.fail = fail
        self.closed = False

    async def health(self) -> bool:
        if self.fail:
            raise RuntimeError("agent probe failed")
        return self.healthy

    async def close(self) -> None:
        self.closed = True


def _app(fake: FakeClient) -> TestClient:
    application = create_app(Settings(), agent_client=cast("AgentClient", fake))
    return TestClient(application)


def test_health_reports_agent_ok() -> None:
    response = _app(FakeClient(healthy=True)).get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"web": "ok", "agent": "ok"}


def test_health_reports_agent_down() -> None:
    response = _app(FakeClient(healthy=False)).get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"web": "ok", "agent": "down"}


def test_health_exception_is_reported_as_down() -> None:
    response = _app(FakeClient(fail=True)).get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"web": "ok", "agent": "down"}


def test_health_without_client_is_down() -> None:
    response = TestClient(create_app(Settings())).get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"web": "ok", "agent": "down"}


def test_lifespan_closes_the_injected_client() -> None:
    fake = FakeClient()
    application = create_app(Settings(), agent_client=cast("AgentClient", fake))

    with TestClient(application) as client:
        assert client.get("/api/health").json() == {"web": "ok", "agent": "ok"}

    assert fake.closed is True
