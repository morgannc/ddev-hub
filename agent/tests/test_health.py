"""Unit tests for the agent health route.

No real Docker, ddev CLI or network access is used: the app is built from an
explicit ``AgentSettings`` pointing at a temporary token file, and requests go
through FastAPI's in-process TestClient.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hub_agent.config import AgentSettings
from hub_agent.main import create_app

TOKEN = "test-agent-token"


def make_settings(tmp_path: Path, token_file: Path) -> AgentSettings:
    return AgentSettings(
        token_file=token_file,
        socket_path=tmp_path / "agent.sock",
        projects_root=tmp_path / "projects",
        site_name="ddev-hub",
        approot=tmp_path / "app",
        host_proc=tmp_path / "proc",
        hostfs=tmp_path / "hostfs",
        disk_mounts=(Path("/"),),
        allowed_projects=None,
        ddev_binary="ddev",
    )


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN, encoding="ascii")
    return TestClient(create_app(settings=make_settings(tmp_path, token_file)))


def test_health_without_token_returns_401(client: TestClient) -> None:
    response = client.get("/v1/health")

    assert response.status_code == 401
    assert response.json() == {"error": {"code": "agent.unauthorized", "message": "unauthorized"}}


def test_health_with_wrong_token_returns_401(client: TestClient) -> None:
    response = client.get("/v1/health", headers={"X-Hub-Agent-Token": "wrong"})

    assert response.status_code == 401
    assert response.json() == {"error": {"code": "agent.unauthorized", "message": "unauthorized"}}


def test_health_with_valid_token_returns_200(client: TestClient) -> None:
    response = client.get("/v1/health", headers={"X-Hub-Agent-Token": TOKEN})

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "name": "hub-agent"}


def test_unknown_route_returns_404_with_stable_body(client: TestClient) -> None:
    response = client.get("/v1/unknown", headers={"X-Hub-Agent-Token": TOKEN})

    assert response.status_code == 404
    assert response.json() == {"error": {"code": "agent.not_found", "message": "not found"}}
