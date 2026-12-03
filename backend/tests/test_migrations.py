"""Alembic migration tests on temporary SQLite databases (no Docker, no ddev)."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

BACKEND_DIR = Path(__file__).resolve().parents[1]
EXPECTED_TABLES = {"users", "sessions", "jobs", "settings", "audit", "project_meta"}


def _config(database_file: Path) -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    config.set_main_option("prepend_sys_path", str(BACKEND_DIR))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database_file}")
    return config


def _tables(database_file: Path) -> set[str]:
    engine = create_engine(f"sqlite:///{database_file}")
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_upgrade_head_creates_the_six_tables(tmp_path: Path) -> None:
    database_file = tmp_path / "hub.db"

    command.upgrade(_config(database_file), "head")

    tables = _tables(database_file)
    assert database_file.exists()
    assert tables - {"alembic_version"} == EXPECTED_TABLES

    engine = create_engine(f"sqlite:///{database_file}")
    try:
        with engine.connect() as connection:
            version = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
    finally:
        engine.dispose()
    assert version == "0002"


def test_jobs_use_type_and_log_path(tmp_path: Path) -> None:
    database_file = tmp_path / "hub.db"

    command.upgrade(_config(database_file), "head")

    engine = create_engine(f"sqlite:///{database_file}")
    try:
        columns = {column["name"] for column in inspect(engine).get_columns("jobs")}
    finally:
        engine.dispose()

    assert "type" in columns
    assert "log_path" in columns
    assert "action" not in columns
    assert "log" not in columns


def test_upgrade_is_idempotent(tmp_path: Path) -> None:
    database_file = tmp_path / "hub.db"
    config = _config(database_file)

    command.upgrade(config, "head")
    command.upgrade(config, "head")

    assert _tables(database_file) - {"alembic_version"} == EXPECTED_TABLES


def test_downgrade_base_removes_the_six_tables(tmp_path: Path) -> None:
    database_file = tmp_path / "hub.db"
    config = _config(database_file)

    command.upgrade(config, "head")
    command.downgrade(config, "base")

    assert _tables(database_file) == {"alembic_version"}
