"""Model-level tests on a temporary SQLite database (no Docker, no ddev)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings
from hub_web.models import AuditEntry, Job, ProjectMeta, Setting, User
from hub_web.models import Session as LoginSession


@pytest.fixture()
def db_session(tmp_path: Path) -> Iterator[tuple[Session, sessionmaker[Session]]]:
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'hub.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)
    session = factory()
    try:
        yield session, factory
    finally:
        session.close()
        engine.dispose()


def _user(email: str = "admin@example.com", role: str = "admin") -> User:
    return User(
        email=email,
        name="Admin",
        password_hash="$argon2id$dummy",
        role=role,
    )


def _session(user_id: int) -> LoginSession:
    now = datetime.now(UTC)
    return LoginSession(
        token_hash="a" * 64,
        user_id=user_id,
        csrf_token="csrf-token",
        created_at=now,
        expires_at=now + timedelta(hours=12),
        last_seen_at=now,
        ip="127.0.0.1",
        user_agent="pytest",
    )


def test_user_round_trip_and_defaults(db_session: tuple[Session, sessionmaker[Session]]) -> None:
    session, _ = db_session
    user = _user()
    session.add(user)
    session.commit()

    stored = session.scalars(select(User).where(User.email == "admin@example.com")).one()

    assert stored.id is not None
    assert stored.language == "en"
    assert stored.active is True
    assert stored.must_change_password is True
    assert isinstance(stored.created_at, datetime)
    assert stored.last_login_at is None


def test_unique_email_is_enforced(db_session: tuple[Session, sessionmaker[Session]]) -> None:
    session, _ = db_session
    session.add(_user())
    session.commit()

    session.add(_user(email="admin@example.com"))

    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


def test_role_check_constraint(db_session: tuple[Session, sessionmaker[Session]]) -> None:
    session, _ = db_session
    session.add(_user(email="viewer@example.com", role="developer"))

    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


def test_session_job_setting_audit_and_meta_round_trip(
    db_session: tuple[Session, sessionmaker[Session]],
) -> None:
    session, _ = db_session
    user = _user()
    session.add(user)
    session.commit()

    login = _session(user.id)
    job = Job(
        id=str(uuid4()),
        project="hub-e2e",
        type="start",
        user_id=user.id,
        log_path="jobs/00000000-0000-0000-0000-000000000000.log",
    )
    setting = Setting(key="excluded_projects", value={"projects": ["legacy"]})
    entry = AuditEntry(
        user_id=user.id,
        ip="127.0.0.1",
        action="project.start",
        target="hub-e2e",
        result="success",
        details={"job_id": job.id},
    )
    meta = ProjectMeta(project="hub-e2e", tags=["demo", "php"], owner="admin@example.com")
    session.add_all([login, job, setting, entry, meta])
    session.commit()
    session.expunge_all()

    stored_login = session.get(LoginSession, login.token_hash)
    stored_job = session.get(Job, job.id)
    stored_setting = session.get(Setting, "excluded_projects")
    stored_entry = session.scalars(select(AuditEntry)).one()
    stored_meta = session.get(ProjectMeta, "hub-e2e")

    assert stored_login is not None and stored_login.user_id == user.id
    assert stored_job is not None
    assert stored_job.status == "queued"
    assert stored_job.type == "start"
    assert stored_job.log_path == "jobs/00000000-0000-0000-0000-000000000000.log"
    assert stored_job.error is None
    assert stored_job.started_at is None
    assert stored_setting is not None
    assert stored_setting.value == {"projects": ["legacy"]}
    assert stored_entry.action == "project.start"
    assert stored_entry.details == {"job_id": job.id}
    assert stored_meta is not None
    assert stored_meta.tags == ["demo", "php"]
    assert stored_meta.owner == "admin@example.com"


def test_primary_keys_are_unique(db_session: tuple[Session, sessionmaker[Session]]) -> None:
    session, _ = db_session
    session.add(Setting(key="theme", value={"name": "dark"}))
    session.commit()

    session.add(Setting(key="theme", value={"name": "light"}))

    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


def test_deleting_a_user_cascades_sessions(
    db_session: tuple[Session, sessionmaker[Session]],
) -> None:
    session, _ = db_session
    user = _user()
    session.add(user)
    session.commit()
    session.add(_session(user.id))
    session.commit()

    session.delete(user)
    session.commit()

    assert session.scalar(select(func.count()).select_from(LoginSession)) == 0


def test_project_meta_defaults(db_session: tuple[Session, sessionmaker[Session]]) -> None:
    session, _ = db_session
    session.add(ProjectMeta(project="fresh"))
    session.commit()

    stored = session.get(ProjectMeta, "fresh")

    assert stored is not None
    assert stored.tags == []
    assert stored.owner == ""
    assert isinstance(stored.updated_at, datetime)
