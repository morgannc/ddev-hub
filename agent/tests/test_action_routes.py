"""Unit tests for the start/stop/restart action routes.

The state and the runner are fakes: no test calls ddev, Docker or the real
action runner. The reservation/409 path is exercised before any stream is
opened, and the stream itself is driven through the in-process TestClient.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient

from hub_agent.config import AgentSettings
from hub_agent.ddev_runner import ActionEvent, ActionRunner
from hub_agent.events import EventBus
from hub_agent.main import create_app
from hub_agent.models import ProjectState
from hub_agent.registry import RegistryEntry
from hub_agent.security import ProjectBusy

TOKEN = "test-agent-token"

LINE_EVENT: ActionEvent = {"type": "line", "stream": "stdout", "line": "hello"}
EXIT_EVENT: ActionEvent = {"type": "exit", "code": 0}


def make_entry(name: str) -> RegistryEntry:
    return RegistryEntry(
        name=name,
        approot=Path("/home") / name,
        docroot=None,
        type="php",
        outside_root=False,
        raw={},
    )


class FakeState:
    def __init__(self, names: list[str]) -> None:
        self._entries = {name: make_entry(name) for name in names}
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


class FakeRunner:
    def __init__(
        self,
        events: list[ActionEvent] | None = None,
        *,
        busy: bool = False,
        fail: bool = False,
    ) -> None:
        self.events = [LINE_EVENT, EXIT_EVENT] if events is None else list(events)
        self.busy = busy
        self.fail = fail
        self.reserved: list[str] = []
        self.released: list[str] = []
        self.calls: list[tuple[str, str, bool]] = []
        self.is_active_flag = False

    def reserve(self, name: str) -> None:
        if self.busy:
            raise ProjectBusy()
        self.reserved.append(name)
        self.is_active_flag = True

    def release(self, name: str) -> None:
        self.released.append(name)
        self.is_active_flag = False

    def is_active(self, name: str) -> bool:
        _ = name
        return self.is_active_flag

    async def stream_action(
        self,
        name: str,
        action: str,
        entry: RegistryEntry,
        *,
        reserved: bool = False,
    ) -> AsyncIterator[ActionEvent]:
        self.calls.append((name, action, reserved))
        if self.fail:
            raise RuntimeError("launch failed")
        for event in self.events:
            yield event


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
    return FakeState(["ddev-hub", "audit", "hub-e2e"])


@pytest.fixture()
def runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture()
def client(
    tmp_path: Path,
    token_file: Path,
    state: FakeState,
    runner: FakeRunner,
) -> TestClient:
    settings = make_settings(tmp_path, token_file)
    return TestClient(
        create_app(settings=settings, state=state, action_runner=cast(ActionRunner, runner))
    )


def auth() -> dict[str, str]:
    return {"X-Hub-Agent-Token": TOKEN}


def read_events(client: TestClient, path: str) -> tuple[int, list[dict[str, object]]]:
    with client.stream("POST", path, headers=auth()) as response:
        status = response.status_code
        body = [json.loads(line) for line in response.iter_lines() if line]
    return status, body


def test_action_without_token_returns_401(client: TestClient, runner: FakeRunner) -> None:
    response = client.post("/v1/projects/hub-e2e/start")

    assert response.status_code == 401
    assert response.json() == {"error": {"code": "agent.unauthorized", "message": "unauthorized"}}
    assert runner.reserved == []
    assert runner.calls == []


def test_self_project_is_forbidden(client: TestClient, runner: FakeRunner) -> None:
    response = client.post("/v1/projects/ddev-hub/start", headers=auth())

    assert response.status_code == 403
    assert response.json() == {
        "error": {"code": "agent.project_forbidden", "message": "project forbidden"}
    }
    assert runner.reserved == []
    assert runner.calls == []


def test_project_outside_the_allowlist_is_forbidden(
    client: TestClient,
    runner: FakeRunner,
) -> None:
    response = client.post("/v1/projects/audit/start", headers=auth())

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "agent.project_forbidden"
    assert runner.reserved == []


def test_unknown_project_returns_404(client: TestClient, runner: FakeRunner) -> None:
    response = client.post("/v1/projects/ghost/start", headers=auth())

    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "agent.project_not_found", "message": "project not found"}
    }
    assert runner.reserved == []


def test_invalid_project_name_returns_404(client: TestClient, runner: FakeRunner) -> None:
    response = client.post("/v1/projects/bad!name/start", headers=auth())

    assert response.status_code == 404
    assert runner.reserved == []


def test_unknown_action_returns_404(client: TestClient, runner: FakeRunner) -> None:
    response = client.post("/v1/projects/ddev-hub/nope", headers=auth())

    assert response.status_code == 404
    assert response.json() == {"error": {"code": "agent.not_found", "message": "not found"}}
    assert runner.reserved == []


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
def test_allowed_action_streams_ndjson_and_releases(
    client: TestClient,
    runner: FakeRunner,
    action: str,
) -> None:
    with client.stream("POST", f"/v1/projects/hub-e2e/{action}", headers=auth()) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/x-ndjson")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        body = [json.loads(line) for line in response.iter_lines() if line]

    assert body == [LINE_EVENT, EXIT_EVENT]
    assert runner.reserved == ["hub-e2e"]
    assert runner.calls == [("hub-e2e", action, True)]
    assert runner.released == ["hub-e2e"]


def test_busy_project_returns_409_before_any_stream(
    tmp_path: Path,
    token_file: Path,
    state: FakeState,
) -> None:
    runner = FakeRunner(busy=True)
    client = TestClient(
        create_app(
            settings=make_settings(tmp_path, token_file),
            state=state,
            action_runner=cast(ActionRunner, runner),
        )
    )

    response = client.post("/v1/projects/hub-e2e/start", headers=auth())

    assert response.status_code == 409
    assert response.json() == {"error": {"code": "agent.project_busy", "message": "project busy"}}
    assert response.headers.get("content-type", "").startswith("application/json")
    assert runner.reserved == []
    assert runner.calls == []
    assert runner.released == []


def test_launch_failure_yields_exit_event_and_releases(
    tmp_path: Path,
    token_file: Path,
    state: FakeState,
) -> None:
    runner = FakeRunner(fail=True)
    client = TestClient(
        create_app(
            settings=make_settings(tmp_path, token_file),
            state=state,
            action_runner=cast(ActionRunner, runner),
        )
    )

    status, body = read_events(client, "/v1/projects/hub-e2e/start")

    assert status == 200
    assert body == [{"type": "exit", "code": 1, "error": "action_failed"}]
    assert runner.released == ["hub-e2e"]
    assert runner.is_active("hub-e2e") is False
