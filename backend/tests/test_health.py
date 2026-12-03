"""Unit tests for the web API health route.

FastAPI's in-process TestClient is used; neither Docker nor ddev is called.
"""

from fastapi.testclient import TestClient

from hub_web.main import app

client = TestClient(app)


def test_health_returns_web_ok_agent_down() -> None:
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"web": "ok", "agent": "down"}


def test_unknown_route_returns_404() -> None:
    response = client.get("/api/unknown")

    assert response.status_code == 404
