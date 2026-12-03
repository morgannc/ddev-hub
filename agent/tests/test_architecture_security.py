"""Architecture and closed-list security tests (SPECS §5.3, §9).

The app is introspected with a fake state so nothing is started. No test calls
Docker, ddev or the network.
"""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import hub_agent
from hub_agent.config import AgentSettings
from hub_agent.ddev_runner import ActionRunner, LogRunner
from hub_agent.events import EventBus
from hub_agent.main import create_app
from hub_agent.models import ProjectState
from hub_agent.registry import RegistryEntry

TOKEN = "test-agent-token"

EXPECTED_ROUTES = {
    "/v1/health",
    "/v1/system",
    "/v1/projects",
    "/v1/projects/{name}",
    "/v1/projects/{name}/start",
    "/v1/projects/{name}/stop",
    "/v1/projects/{name}/restart",
    "/v1/projects/{name}/logs",
    "/v1/events",
    "/v1/rescan",
}


class FakeState:
    def __init__(self) -> None:
        self.event_bus = EventBus()

    def snapshot(self) -> list[ProjectState]:
        return []

    def registry_snapshot(self) -> dict[str, RegistryEntry]:
        return {}

    def get(self, name: str) -> ProjectState | None:
        _ = name
        return None

    async def rescan(self) -> list[ProjectState]:
        return []


def make_settings(tmp_path: Path) -> AgentSettings:
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN, encoding="ascii")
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
def app(tmp_path: Path) -> FastAPI:
    return create_app(settings=make_settings(tmp_path), state=FakeState())


def route_paths(app: FastAPI) -> set[str]:
    paths: set[str] = set()
    for route in app.routes:
        path = getattr(route, "path", None)
        if isinstance(path, str):
            paths.add(path)
    return paths


def test_only_the_closed_list_of_routes_is_exposed(app: FastAPI) -> None:
    assert route_paths(app) == EXPECTED_ROUTES


def test_every_route_requires_the_agent_token(app: FastAPI) -> None:
    client = TestClient(app)

    for route in app.routes:
        methods = getattr(route, "methods", None)
        if methods is None:
            continue
        path = getattr(route, "path", "").replace("{name}", "alpha")
        for method in methods:
            if method in {"HEAD", "OPTIONS"}:
                continue
            response = client.request(method, path)
            assert response.status_code == 401, (method, path)
            assert response.json() == {
                "error": {"code": "agent.unauthorized", "message": "unauthorized"}
            }


def _package_sources() -> list[Path]:
    root = Path(hub_agent.__file__).resolve().parent
    return sorted(root.glob("*.py"))


@pytest.mark.parametrize("needle", ["create_subprocess_shell", "shell=True", "os.system"])
def test_agent_sources_never_use_a_shell(needle: str) -> None:
    offenders = [
        path.name for path in _package_sources() if needle in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_runner_uses_an_argument_list_with_create_subprocess_exec() -> None:
    source = inspect.getsource(ActionRunner._run)

    assert "create_subprocess_exec(" in source
    assert "create_subprocess_shell" not in source
    assert "shell=" not in source
    assert '"DDEV_NONINTERACTIVE": "true"' in source


def test_log_runner_uses_an_argument_list_with_create_subprocess_exec() -> None:
    source = inspect.getsource(LogRunner.stream_logs)

    assert "create_subprocess_exec(" in source
    assert "create_subprocess_shell" not in source
    assert "shell=" not in source
    assert '"DDEV_NONINTERACTIVE": "true"' in source
    assert '"--tail"' in source
    assert '"-f"' in source
