"""Unit tests for hub_web.db (temporary SQLite files only)."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from hub_web import models  # noqa: F401  (registers tables on Base.metadata)
from hub_web.config import Settings
from hub_web.db import (
    Base,
    configure_session_factory,
    create_all,
    create_engine_from_settings,
    get_db,
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(database_url=f"sqlite:///{tmp_path / 'hub.db'}")


def test_engine_creation_does_not_touch_database_file(tmp_path: Path) -> None:
    database_file = tmp_path / "hub.db"
    settings = Settings(database_url=f"sqlite:///{database_file}")

    engine = create_engine_from_settings(settings)

    assert not database_file.exists()
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    assert database_file.exists()
    engine.dispose()


def test_sqlite_engine_uses_single_thread_check_disabled(tmp_path: Path) -> None:
    engine = create_engine_from_settings(_settings(tmp_path))

    assert engine.dialect.name == "sqlite"
    _args, kwargs = engine.dialect.create_connect_args(engine.url)
    assert kwargs.get("check_same_thread") is False
    engine.dispose()


def test_create_all_creates_six_tables(tmp_path: Path) -> None:
    engine = create_engine_from_settings(_settings(tmp_path))

    create_all(engine)

    tables = set(inspect(engine).get_table_names())
    assert tables == {"users", "sessions", "jobs", "settings", "audit", "project_meta"}
    assert set(Base.metadata.tables) == tables
    engine.dispose()


def test_get_db_yields_a_working_session(tmp_path: Path) -> None:
    engine = create_engine_from_settings(_settings(tmp_path))
    create_all(engine)
    configure_session_factory(engine)

    dependency = get_db()
    session = next(dependency)

    try:
        assert isinstance(session, Session)
        assert session.execute(text("SELECT 1")).scalar_one() == 1
    finally:
        dependency.close()
        engine.dispose()
