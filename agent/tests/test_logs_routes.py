"""Unit tests for the log follow route.

The log runner is a fake: no test calls ddev, Docker or the real log stream.
The route validation (service regex, tail bounds, registry presence, token) is
exercised through the in-process TestClient.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient

from hub_agent.config import AgentSettings
from hub_agent.ddev_runner import ActionEvent, LogRunner
from hub_agent.events import EventBus
from hub_agent.main import create_app
from hub_agent.models import ProjectState
from hub_agent.registry import RegistryEntry

TOKEN = "test-agent-token"

LINE_EVENT: ActionEvent = {"type": "line", "stream": "stdout", "line": "log line"}
EXIT_EVENT: ActionEvent = {"type": "exit", "code": 0}


def make_entry(name: str, *, outside_root: bool = False) -> RegistryEntry:
    return RegistryEntry(
        name=name,
        approot=Path("/home") / name,
        docroot=None,
        type="php",
        outside_root=outside_root,
        raw={},
    )


class FakeState:
    def __init__(self, names: list[str], *, outside_root: list[str] | None = None) -> None:
        self._entries = {name: make_entry(name) for name in names}
        for name in outside_root or []:
            self._entries[name] = make_entry(name, outside_root=True)
        self.event_bus = EventBus()

    def snapshot(self) -> list[ProjectState]:
        return []

    def registry_snapshot(self) -> dict[str, RegistryEntry]:
        return dict(self._entries)

    def get(self, name: str) -> ProjectState | None:
        _ = name
        return None

    async def rescan(self) -> list[ProjectState]:
        return []


class FakeLogRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int]] = []

    async def stream_logs(
        self,
        entry: RegistryEntry,
        service: str,
        tail: int,
    ) -> AsyncIterator[ActionEvent]:
        self.calls.append((entry.name, service, tail))
        yield LINE_EVENT
        yield EXIT_EVENT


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
        allowed_projects=frozenset({"hub-e2e"}),
        ddev_binary="ddev",
    )


@pytest.fixture()
def token_file(tmp_path: Path) -> Path:
    path = tmp_path / "token"
    path.write_text(TOKEN, encoding="ascii")
    return path


@pytest.fixture()
def state() -> FakeState:
    return FakeState(["ddev-hub", "hub-e2e", "audit"], outside_root=["outside"])


@pytest.fixture()
def log_runner() -> FakeLogRunner:
    return FakeLogRunner()


@pytest.fixture()
def client(
    tmp_path: Path,
    token_file: Path,
    state: FakeState,
    log_runner: FakeLogRunner,
) -> TestClient:
    return TestClient(
        create_app(
            settings=make_settings(tmp_path, token_file),
            state=state,
            log_runner=cast(LogRunner, log_runner),
        )
    )


def auth() -> dict[str, str]:
    return {"X-Hub-Agent-Token": TOKEN}


def get_logs(
    client: TestClient,
    name: str,
    **params: object,
) -> tuple[int, list[dict[str, object]]]:
    with client.stream(
        "GET",
        f"/v1/projects/{name}/logs",
        params=params,
        headers=auth(),
    ) as response:
        status = response.status_code
        body = [json.loads(line) for line in response.iter_lines() if line]
    return status, body


def test_logs_without_token_returns_401(client: TestClient, log_runner: FakeLogRunner) -> None:
    response = client.get("/v1/projects/ddev-hub/logs", params={"service": "web"})

    assert response.status_code == 401
    assert response.json() == {"error": {"code": "agent.unauthorized", "message": "unauthorized"}}
    assert log_runner.calls == []


def test_self_project_logs_are_forbidden(client: TestClient, log_runner: FakeLogRunner) -> None:
    response = client.get(
        "/v1/projects/ddev-hub/logs",
        params={"service": "web"},
        headers=auth(),
    )

    assert response.status_code == 403
    assert response.json() == {
        "error": {"code": "agent.project_forbidden", "message": "project forbidden"}
    }
    assert log_runner.calls == []


def test_outside_root_logs_are_forbidden(client: TestClient, log_runner: FakeLogRunner) -> None:
    response = client.get(
        "/v1/projects/outside/logs",
        params={"service": "web"},
        headers=auth(),
    )

    assert response.status_code == 403
    assert response.json() == {
        "error": {"code": "agent.project_forbidden", "message": "project forbidden"}
    }
    assert log_runner.calls == []


def test_non_allowlisted_project_logs_still_stream(
    client: TestClient,
    log_runner: FakeLogRunner,
) -> None:
    status, body = get_logs(client, "audit", service="web")

    assert status == 200
    assert body == [LINE_EVENT, EXIT_EVENT]
    assert log_runner.calls == [("audit", "web", 200)]


def test_default_tail_is_200(client: TestClient, log_runner: FakeLogRunner) -> None:
    status, body = get_logs(client, "hub-e2e", service="web")

    assert status == 200
    assert body == [LINE_EVENT, EXIT_EVENT]
    assert log_runner.calls == [("hub-e2e", "web", 200)]


def test_unknown_project_returns_404(client: TestClient, log_runner: FakeLogRunner) -> None:
    response = client.get(
        "/v1/projects/ghost/logs",
        params={"service": "web"},
        headers=auth(),
    )

    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "agent.project_not_found", "message": "project not found"}
    }
    assert log_runner.calls == []


def test_invalid_project_name_returns_404(client: TestClient) -> None:
    response = client.get(
        "/v1/projects/bad!name/logs",
        params={"service": "web"},
        headers=auth(),
    )

    assert response.status_code == 404


def test_invalid_service_returns_422(client: TestClient, log_runner: FakeLogRunner) -> None:
    response = client.get(
        "/v1/projects/ddev-hub/logs",
        params={"service": "bad;rm"},
        headers=auth(),
    )

    assert response.status_code == 422
    assert log_runner.calls == []


@pytest.mark.parametrize("tail", [0, 1001])
def test_tail_out_of_bounds_returns_422(
    client: TestClient,
    log_runner: FakeLogRunner,
    tail: int,
) -> None:
    response = client.get(
        "/v1/projects/ddev-hub/logs",
        params={"service": "web", "tail": tail},
        headers=auth(),
    )

    assert response.status_code == 422
    assert log_runner.calls == []


def test_tail_max_is_accepted(client: TestClient, log_runner: FakeLogRunner) -> None:
    status, _ = get_logs(client, "hub-e2e", service="web", tail=1000)

    assert status == 200
    assert log_runner.calls == [("hub-e2e", "web", 1000)]
