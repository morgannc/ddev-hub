"""Unit tests for the project, event and rescan routes.

The state is a fake backed by a real :class:`EventBus`; the app is built with
``create_app(state=...)`` so no runtime, Docker daemon or ddev CLI is touched.
The NDJSON generator is exercised directly, which avoids streaming an infinite
response through the test client.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient

from hub_agent.config import AgentSettings
from hub_agent.events import EventBus, event_stream
from hub_agent.main import create_app
from hub_agent.models import ProjectState
from hub_agent.registry import RegistryEntry

TOKEN = "test-agent-token"


def make_project(name: str, *, self_: bool = False) -> ProjectState:
    return ProjectState(
        name=name,
        approot=f"/home/{name}",
        status="running",
        self=self_,
        last_seen="2026-01-01T00:00:00+00:00",
    )


class FakeState:
    def __init__(self, states: list[ProjectState]) -> None:
        self._states: dict[str, ProjectState] = {state.name: state for state in states}
        self.event_bus = EventBus()
        self.rescan_calls = 0

    def snapshot(self) -> list[ProjectState]:
        return [self._states[name].model_copy() for name in sorted(self._states)]

    def registry_snapshot(self) -> dict[str, RegistryEntry]:
        return {}

    def get(self, name: str) -> ProjectState | None:
        found = self._states.get(name)
        return None if found is None else found.model_copy()

    async def rescan(self) -> list[ProjectState]:
        self.rescan_calls += 1
        return self.snapshot()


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
def state() -> FakeState:
    return FakeState([make_project("ddev-hub", self_=True), make_project("alpha")])


@pytest.fixture()
def client(tmp_path: Path, token_file: Path, state: FakeState) -> TestClient:
    settings = make_settings(tmp_path, token_file)
    return TestClient(create_app(settings=settings, state=state))


def auth() -> dict[str, str]:
    return {"X-Hub-Agent-Token": TOKEN}


def test_projects_without_token_returns_401(client: TestClient) -> None:
    response = client.get("/v1/projects")

    assert response.status_code == 401
    assert response.json() == {"error": {"code": "agent.unauthorized", "message": "unauthorized"}}


def test_projects_lists_sorted_states_including_self(client: TestClient) -> None:
    response = client.get("/v1/projects", headers=auth())

    assert response.status_code == 200
    payload = response.json()
    projects = payload["projects"]
    assert [project["name"] for project in projects] == ["alpha", "ddev-hub"]
    by_name = {project["name"]: project for project in projects}
    assert by_name["ddev-hub"]["self"] is True
    assert by_name["alpha"]["self"] is False


def test_single_project_is_readable_including_self(client: TestClient) -> None:
    response = client.get("/v1/projects/ddev-hub", headers=auth())

    assert response.status_code == 200
    assert response.json()["name"] == "ddev-hub"
    assert response.json()["self"] is True


def test_invalid_project_name_returns_404(client: TestClient) -> None:
    response = client.get("/v1/projects/bad!name", headers=auth())

    assert response.status_code == 404
    assert response.json() == {"error": {"code": "agent.not_found", "message": "not found"}}


def test_slash_in_project_name_returns_404(client: TestClient) -> None:
    response = client.get("/v1/projects/bad/name", headers=auth())

    assert response.status_code == 404
    assert response.json() == {"error": {"code": "agent.not_found", "message": "not found"}}


def test_unknown_project_returns_404(client: TestClient) -> None:
    response = client.get("/v1/projects/ghost", headers=auth())

    assert response.status_code == 404
    assert response.json() == {"error": {"code": "agent.not_found", "message": "not found"}}


def test_rescan_calls_state_and_is_idempotent(client: TestClient, state: FakeState) -> None:
    first = client.post("/v1/rescan", headers=auth())
    second = client.post("/v1/rescan", headers=auth())

    assert first.status_code == 200
    assert first.json() == {"status": "ok", "count": 2}
    assert second.status_code == 200
    assert second.json() == {"status": "ok", "count": 2}
    assert state.rescan_calls == 2


def test_rescan_without_token_returns_401(client: TestClient) -> None:
    response = client.post("/v1/rescan")

    assert response.status_code == 401


def test_events_route_returns_ndjson_headers(client: TestClient) -> None:
    with client.stream("GET", "/v1/events", headers=auth()) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/x-ndjson")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"


async def test_event_stream_yields_ndjson_and_unsubscribes() -> None:
    bus = EventBus()
    stream = cast(AsyncGenerator[str, None], event_stream(bus))
    pending = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    assert bus.subscriber_count == 1

    bus.publish({"type": "heartbeat", "timestamp": "2026-01-01T00:00:00+00:00"})

    line = await asyncio.wait_for(pending, 1.0)
    assert line.endswith("\n")
    assert line.count("\n") == 1
    assert json.loads(line) == {
        "type": "heartbeat",
        "timestamp": "2026-01-01T00:00:00+00:00",
    }

    await stream.aclose()
    assert bus.subscriber_count == 0


async def test_event_stream_unsubscribes_when_closed_before_first_event() -> None:
    bus = EventBus()
    stream = cast(AsyncGenerator[str, None], event_stream(bus))
    pending = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    assert bus.subscriber_count == 1

    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    await stream.aclose()

    assert bus.subscriber_count == 0


def test_unknown_route_returns_404_with_stable_body(client: TestClient) -> None:
    response = client.get("/v1/nope", headers=auth())

    assert response.status_code == 404
    assert response.json() == {"error": {"code": "agent.not_found", "message": "not found"}}
