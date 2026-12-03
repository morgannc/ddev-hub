"""Unit tests for ``GET /v1/system`` and token rotation.

The system probe is a fake returning a fixed payload; no test imports
``docker`` or ``psutil`` and no test talks to Docker or the ddev CLI.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hub_agent.config import AgentSettings
from hub_agent.main import create_app
from hub_agent.models import SystemInfo

TOKEN = "test-agent-token"

SYSTEM_INFO = SystemInfo(
    ddev_version="v1.25.5",
    docker_version="27.5.1",
    os="Debian GNU/Linux 12 (bookworm)",
    hostname="host-01",
    cpu_count=8,
    memory_total_bytes=16_000_000_000,
    memory_available_bytes=9_500_000_000,
    load_average=[0.5, 0.25, 0.1],
)


class FakeProbe:
    def __init__(self, info: SystemInfo) -> None:
        self._info = info

    async def collect(self) -> SystemInfo:
        return self._info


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
def token_file(tmp_path: Path) -> Path:
    path = tmp_path / "token"
    path.write_text(TOKEN, encoding="ascii")
    return path


@pytest.fixture()
def client(tmp_path: Path, token_file: Path) -> TestClient:
    settings = make_settings(tmp_path, token_file)
    return TestClient(create_app(settings=settings, probe=FakeProbe(SYSTEM_INFO)))


def test_system_with_valid_token_returns_exact_fields(client: TestClient) -> None:
    response = client.get("/v1/system", headers={"X-Hub-Agent-Token": TOKEN})

    assert response.status_code == 200
    assert response.json() == {
        "ddev_version": "v1.25.5",
        "docker_version": "27.5.1",
        "os": "Debian GNU/Linux 12 (bookworm)",
        "hostname": "host-01",
        "cpu_count": 8,
        "memory_total_bytes": 16_000_000_000,
        "memory_available_bytes": 9_500_000_000,
        "load_average": [0.5, 0.25, 0.1],
    }


def test_system_without_token_returns_401(client: TestClient) -> None:
    response = client.get("/v1/system")

    assert response.status_code == 401
    assert response.json() == {"error": {"code": "agent.unauthorized", "message": "unauthorized"}}


def test_token_rotation_is_picked_up_between_requests(tmp_path: Path, token_file: Path) -> None:
    settings = make_settings(tmp_path, token_file)
    client = TestClient(create_app(settings=settings, probe=FakeProbe(SYSTEM_INFO)))

    assert client.get("/v1/system", headers={"X-Hub-Agent-Token": TOKEN}).status_code == 200

    token_file.write_text("rotated-token", encoding="ascii")

    assert client.get("/v1/system", headers={"X-Hub-Agent-Token": TOKEN}).status_code == 401
    assert (
        client.get("/v1/system", headers={"X-Hub-Agent-Token": "rotated-token"}).status_code == 200
    )


def test_unknown_route_returns_404_with_stable_body(client: TestClient) -> None:
    response = client.get("/v1/unknown", headers={"X-Hub-Agent-Token": TOKEN})

    assert response.status_code == 404
    assert response.json() == {"error": {"code": "agent.not_found", "message": "not found"}}
