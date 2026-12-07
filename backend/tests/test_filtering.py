"""Tests for excluded-project loading and live filtering.

Each test uses a temporary SQLite database and a fake agent source: no real
database, Docker or ddev is touched.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterable
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from hub_web.agent_client import AgentClient
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings
from hub_web.main import create_app
from hub_web.models import Setting
from hub_web.settings_store import EXCLUDED_PROJECTS_KEY, load_excluded_projects
from hub_web.state import LiveState

Project = dict[str, object]


def _settings(tmp_path: Path) -> Settings:
    return Settings(database_url=f"sqlite:///{tmp_path / 'hub.db'}")


def _database_with(tmp_path: Path, value: object) -> Settings:
    settings = _settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)
    with Session(engine) as session:
        session.add(Setting(key=EXCLUDED_PROJECTS_KEY, value=value))
        session.commit()
    engine.dispose()
    return settings


def _empty_database(tmp_path: Path) -> Settings:
    settings = _settings(tmp_path)
    engine = create_engine_from_settings(settings)
    create_all(engine)
    engine.dispose()
    return settings


def test_load_excluded_projects_returns_the_validated_set(tmp_path: Path) -> None:
    settings = _database_with(tmp_path, ["audit", "tech-hub", "ok_project-2"])

    assert load_excluded_projects(settings) == {"audit", "tech-hub", "ok_project-2"}


def test_invalid_names_are_ignored(tmp_path: Path) -> None:
    settings = _database_with(
        tmp_path,
        ["audit", "-leading-dash", "has space", "a" * 64, 42, None],
    )

    assert load_excluded_projects(settings) == {"audit"}


def test_missing_row_returns_an_empty_set(tmp_path: Path) -> None:
    assert load_excluded_projects(_empty_database(tmp_path)) == set()


def test_malformed_value_returns_an_empty_set(tmp_path: Path) -> None:
    settings = _database_with(tmp_path, {"audit": True})

    assert load_excluded_projects(settings) == set()


def test_database_error_returns_an_empty_set_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    broken = tmp_path / "as-a-directory"
    broken.mkdir()
    settings = Settings(database_url=f"sqlite:///{broken}")

    assert load_excluded_projects(settings) == set()
    assert "could not load excluded projects" in caplog.text


class FakeAgentSource:
    """In-memory agent source driven by a queue."""

    def __init__(self, projects: list[Project]) -> None:
        self.projects: list[Project] = [dict(project) for project in projects]
        self.events: asyncio.Queue[dict[str, object] | None] = asyncio.Queue()
        self.stream_started = asyncio.Event()

    async def list_projects(self) -> list[Project]:
        return [dict(project) for project in self.projects]

    async def stream_events(self) -> AsyncIterator[dict[str, object]]:
        self.stream_started.set()
        while True:
            item = await self.events.get()
            if item is None:
                return
            yield item


async def _wait_until(predicate: Callable[[], bool], timeout: float = 1.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0)


async def test_set_excluded_projects_masks_reads_and_events() -> None:
    fake = FakeAgentSource(
        [
            {"name": "alpha"},
            {"name": "audit"},
            {"name": "tech-hub"},
            {"name": "ddev-hub", "self": True},
        ]
    )
    state = LiveState(Settings(), fake, excluded_projects={"audit", "tech-hub"})

    await state.start()
    await _wait_until(lambda: state.agent_connected and fake.stream_started.is_set())
    try:
        assert [project["name"] for project in state.projects()] == ["alpha"]
        assert state.get_project("audit") is None
        assert state.get_project("tech-hub") is None
        assert state.get_project("alpha") == {"name": "alpha"}

        subscription = state.subscribe()
        pending: asyncio.Future[tuple[int, dict[str, object]]] = asyncio.ensure_future(
            anext(subscription)
        )
        await _wait_until(lambda: len(state._subscribers) == 1)

        fake.events.put_nowait(
            {"type": "project.updated", "project": {"name": "audit", "status": "running"}}
        )
        fake.events.put_nowait(
            {
                "type": "metrics.projects",
                "projects": {
                    "ddev-hub": {"cpu_percent": 9.0, "memory_mb": 10.0},
                    "ghost": {"cpu_percent": 8.0, "memory_mb": 9.0},
                    "alpha": {"cpu_percent": 1.0, "memory_mb": 2.0},
                },
            }
        )
        fake.events.put_nowait(
            {"type": "project.updated", "project": {"name": "alpha", "status": "running"}}
        )
        event_id, event = await asyncio.wait_for(pending, 1.0)

        assert event_id == 1
        assert event["type"] == "metrics.projects"
        assert event["projects"] == {"alpha": {"cpu_percent": 1.0, "memory_mb": 2.0}}

        event_id, event = await asyncio.wait_for(anext(subscription), 1.0)
        assert event_id == 2
        assert event["project"] == {"name": "alpha", "status": "running"}
        await subscription.aclose()

        state.set_excluded_projects({"alpha"})
        assert [project["name"] for project in state.projects()] == ["audit", "tech-hub"]
        assert state.get_project("alpha") is None
    finally:
        await state.stop()


class _FakeClient:
    async def health(self) -> bool:
        return True

    async def close(self) -> None:
        return None


class _RecordingState:
    def __init__(self) -> None:
        self.excluded: set[str] | None = None
        self.started = False

    def set_excluded_projects(self, names: Iterable[str]) -> None:
        self.excluded = set(names)

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        return None


def test_lifespan_applies_database_exclusions_to_an_injected_state(tmp_path: Path) -> None:
    settings = _database_with(tmp_path, ["audit", "tech-hub"])
    state = _RecordingState()
    application = create_app(
        settings,
        agent_client=cast("AgentClient", _FakeClient()),
        live_state=cast("LiveState", state),
    )

    with TestClient(application) as client:
        assert client.get("/api/health").status_code == 200

    assert state.excluded == {"audit", "tech-hub"}
    assert state.started is True
