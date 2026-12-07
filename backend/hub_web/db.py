"""Database engine and session helpers for the DDEV Hub web API.

Nothing here runs at import time: the engine is created lazily from the
application settings, so importing :mod:`hub_web.main` never opens (or
creates) the SQLite file.
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, MetaData, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import Settings, get_settings

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Declarative base shared by every ORM model."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


SessionLocal: sessionmaker[Session] = sessionmaker(
    autoflush=False,
    expire_on_commit=False,
)


def create_engine_from_settings(settings: Settings) -> Engine:
    """Build an engine for the configured database URL.

    Creating the engine does not connect to the database, so the SQLite file
    is not created until the first connection or migration.
    """
    kwargs: dict[str, Any] = {"future": True, "pool_pre_ping": True}
    if settings.database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(settings.database_url, **kwargs)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def _configure_sqlite(dbapi_connection: Any, connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()

    return engine


def configure_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Bind the shared session factory to ``engine``."""
    SessionLocal.configure(bind=engine)
    return SessionLocal


def _ensure_session_factory() -> None:
    if SessionLocal.kw.get("bind") is None:
        configure_session_factory(create_engine_from_settings(get_settings()))


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a database session."""
    _ensure_session_factory()
    with SessionLocal() as session:
        yield session


def create_all(engine: Engine) -> None:
    """Create every table directly from the metadata (tests and tooling)."""
    from . import models  # noqa: F401  (registers all tables on Base.metadata)

    Base.metadata.create_all(engine)
