"""Password, session and ``get_current_user`` tests (temporary SQLite only)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

import pytest
from argon2 import PasswordHasher as Argon2PasswordHasher
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from hub_web.auth import (
    SESSION_COOKIE,
    PasswordHasher,
    create_session,
    generate_secret,
    hash_password,
    hash_token,
    resolve_session,
    resolve_session_record,
    revoke_session,
    revoke_user_sessions,
    validate_password,
    verify_password,
)
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings, get_db
from hub_web.dependencies import get_current_user
from hub_web.errors import ApiError, error_response
from hub_web.models import Session as LoginSession
from hub_web.models import User

MAX_AGE = 7 * 24 * 60 * 60


@pytest.fixture()
def db(tmp_path: Path) -> Iterator[tuple[Session, sessionmaker[Session]]]:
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


def _user(db: Session, email: str = "admin@example.com", *, active: bool = True) -> User:
    user = User(
        email=email,
        name="Admin",
        password_hash="hash",
        role="admin",
        active=active,
    )
    db.add(user)
    db.commit()
    return user


def test_argon2id_hash_verify_and_rehash() -> None:
    hasher = PasswordHasher()
    password = "correct horse battery"
    encoded = hasher.hash(password)

    assert encoded != password
    assert encoded.startswith("$argon2id$")
    assert hasher.verify(encoded, password) is True
    assert hasher.verify(encoded, "wrong password") is False
    assert hasher.needs_rehash(encoded) is False
    assert hasher.needs_rehash("not-a-hash") is True


def test_password_helpers_and_rehash_for_weak_parameters() -> None:
    encoded = hash_password("a twelve char secret")
    assert verify_password(encoded, "a twelve char secret") is True
    assert verify_password(encoded, "nope") is False

    weak = PasswordHasher(Argon2PasswordHasher(time_cost=1, memory_cost=8, parallelism=1))
    weak_hash = weak.hash("another secret value")
    assert PasswordHasher().needs_rehash(weak_hash) is True


def test_validate_password_length_bounds() -> None:
    with pytest.raises(ApiError) as short:
        validate_password("a" * 11)
    assert short.value.status_code == 422
    assert short.value.code == "web.validation_error"
    assert short.value.params["field"] == "new_password"

    validate_password("a" * 12)
    validate_password("a" * 1024)

    with pytest.raises(ApiError) as long:
        validate_password("a" * 1025)
    assert long.value.status_code == 422
    assert long.value.params["field"] == "new_password"


def test_generate_secret_and_hash_token() -> None:
    first = generate_secret()
    second = generate_secret()

    assert first != second
    assert len(first) >= 40
    assert set(first) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    digest = hash_token(first)
    assert len(digest) == 64
    assert digest == hash_token(first)
    assert digest != first


def test_create_session_stores_only_the_hash(db: tuple[Session, sessionmaker[Session]]) -> None:
    session, _factory = db
    user = _user(session)

    record = create_session(
        session,
        user,
        ip="127.0.0.1",
        user_agent="pytest",
        ttl_seconds=3600,
        max_age_seconds=MAX_AGE,
    )

    stored = session.scalars(select(LoginSession)).all()
    assert len(stored) == 1
    assert stored[0].token_hash == hash_token(record.token)
    assert stored[0].token_hash == record.token_hash
    assert record.token not in {row.token_hash for row in stored}
    assert stored[0].csrf_token == record.csrf_token
    assert len(stored[0].csrf_token) >= 40
    assert stored[0].ip == "127.0.0.1"
    assert record.expires_at > datetime.now(UTC)


def test_create_session_clamps_initial_expiry_to_absolute_max_age(
    db: tuple[Session, sessionmaker[Session]],
) -> None:
    session, _factory = db
    user = _user(session)

    record = create_session(
        session,
        user,
        ip="",
        user_agent="",
        ttl_seconds=30 * 24 * 3600,
        max_age_seconds=3600,
    )

    row = session.get(LoginSession, record.token_hash)
    assert row is not None
    assert row.expires_at == row.created_at + timedelta(seconds=3600)


def test_resolve_session_returns_user_and_slides_ttl(
    db: tuple[Session, sessionmaker[Session]],
) -> None:
    session, _factory = db
    user = _user(session)
    record = create_session(
        session,
        user,
        ip="1.2.3.4",
        user_agent="ua",
        ttl_seconds=100,
        max_age_seconds=MAX_AGE,
    )
    row = session.get(LoginSession, record.token_hash)
    assert row is not None
    row.last_seen_at = datetime.now(UTC) - timedelta(seconds=120)
    session.commit()
    before = row.expires_at

    resolved = resolve_session(session, record.token, ttl_seconds=500, max_age_seconds=MAX_AGE)

    assert resolved is not None
    assert resolved.id == user.id
    refreshed = session.get(LoginSession, record.token_hash)
    assert refreshed is not None
    assert refreshed.expires_at > before
    assert refreshed.last_seen_at is not None


def test_session_past_absolute_max_age_is_rejected(
    db: tuple[Session, sessionmaker[Session]],
) -> None:
    session, _factory = db
    user = _user(session)
    record = create_session(
        session,
        user,
        ip="",
        user_agent="",
        ttl_seconds=3600,
        max_age_seconds=3600,
    )
    row = session.get(LoginSession, record.token_hash)
    assert row is not None
    now = datetime.now(UTC)
    row.created_at = now - timedelta(seconds=3601)
    row.expires_at = now + timedelta(seconds=3600)
    session.commit()

    assert (
        resolve_session_record(session, record.token, ttl_seconds=3600, max_age_seconds=3600)
        is None
    )
    assert resolve_session(session, record.token, ttl_seconds=3600, max_age_seconds=3600) is None


def test_expires_at_is_clamped_to_absolute_deadline(
    db: tuple[Session, sessionmaker[Session]],
) -> None:
    session, _factory = db
    user = _user(session)
    record = create_session(
        session,
        user,
        ip="",
        user_agent="",
        ttl_seconds=MAX_AGE,
        max_age_seconds=MAX_AGE,
    )
    row = session.get(LoginSession, record.token_hash)
    assert row is not None
    now = datetime.now(UTC)
    row.created_at = now - timedelta(seconds=MAX_AGE - 300)
    row.last_seen_at = now - timedelta(seconds=120)
    row.expires_at = now + timedelta(seconds=1000)
    session.commit()

    assert (
        resolve_session_record(session, record.token, ttl_seconds=MAX_AGE, max_age_seconds=MAX_AGE)
        is not None
    )

    session.expire_all()
    row = session.get(LoginSession, record.token_hash)
    assert row is not None
    assert row.expires_at == row.created_at + timedelta(seconds=MAX_AGE)


def test_unknown_revoked_expired_and_inactive_yield_none(
    db: tuple[Session, sessionmaker[Session]],
) -> None:
    session, _factory = db
    user = _user(session)
    record = create_session(
        session, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=MAX_AGE
    )

    assert (
        resolve_session(session, "unknown-token", ttl_seconds=3600, max_age_seconds=MAX_AGE) is None
    )

    assert revoke_session(session, record.token) is True
    assert resolve_session(session, record.token, ttl_seconds=3600, max_age_seconds=MAX_AGE) is None

    second = create_session(
        session, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=MAX_AGE
    )
    row = session.get(LoginSession, second.token_hash)
    assert row is not None
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    session.commit()
    assert resolve_session(session, second.token, ttl_seconds=3600, max_age_seconds=MAX_AGE) is None

    inactive = _user(session, email="inactive@example.com", active=False)
    third = create_session(
        session, inactive, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=MAX_AGE
    )
    assert resolve_session(session, third.token, ttl_seconds=3600, max_age_seconds=MAX_AGE) is None


def test_resolve_session_record_without_touch_keeps_timestamps(
    db: tuple[Session, sessionmaker[Session]],
) -> None:
    session, _factory = db
    user = _user(session)
    record = create_session(
        session, user, ip="", user_agent="", ttl_seconds=100, max_age_seconds=MAX_AGE
    )

    session.expire_all()
    row = session.get(LoginSession, record.token_hash)
    assert row is not None
    row.last_seen_at = datetime.now(UTC) - timedelta(seconds=120)
    session.commit()
    session.expire_all()
    row = session.get(LoginSession, record.token_hash)
    assert row is not None
    before_seen = row.last_seen_at
    before_expires = row.expires_at

    resolved = resolve_session_record(
        session, record.token, ttl_seconds=9999, max_age_seconds=MAX_AGE, touch=False
    )

    assert resolved is not None
    assert resolved[1].id == user.id
    session.expire_all()
    row = session.get(LoginSession, record.token_hash)
    assert row is not None
    assert row.last_seen_at == before_seen
    assert row.expires_at == before_expires


def test_touch_is_throttled_to_one_write_per_interval(
    db: tuple[Session, sessionmaker[Session]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, _factory = db
    user = _user(session)
    record = create_session(
        session, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=MAX_AGE
    )
    session.expire_all()
    row = session.get(LoginSession, record.token_hash)
    assert row is not None
    first_seen = row.last_seen_at
    first_expires = row.expires_at

    commits: list[int] = []
    original_commit = session.commit

    def counting_commit() -> None:
        commits.append(1)
        original_commit()

    monkeypatch.setattr(session, "commit", counting_commit)

    assert (
        resolve_session_record(session, record.token, ttl_seconds=3600, max_age_seconds=MAX_AGE)
        is not None
    )
    assert (
        resolve_session_record(session, record.token, ttl_seconds=3600, max_age_seconds=MAX_AGE)
        is not None
    )
    assert commits == []
    session.expire_all()
    row = session.get(LoginSession, record.token_hash)
    assert row is not None
    assert row.last_seen_at == first_seen
    assert row.expires_at == first_expires

    aged = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=120)
    row.last_seen_at = aged
    original_commit()

    assert (
        resolve_session_record(session, record.token, ttl_seconds=3600, max_age_seconds=MAX_AGE)
        is not None
    )
    assert commits == [1]
    session.expire_all()
    row = session.get(LoginSession, record.token_hash)
    assert row is not None
    assert row.last_seen_at > aged
    assert row.expires_at > first_expires


def test_resolve_session_record_without_touch_rejects_invalid_sessions(
    db: tuple[Session, sessionmaker[Session]],
) -> None:
    session, _factory = db
    user = _user(session)

    assert (
        resolve_session_record(session, "", ttl_seconds=3600, max_age_seconds=MAX_AGE, touch=False)
        is None
    )
    assert (
        resolve_session_record(
            session, "unknown-token", ttl_seconds=3600, max_age_seconds=MAX_AGE, touch=False
        )
        is None
    )

    revoked = create_session(
        session, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=MAX_AGE
    )
    assert revoke_session(session, revoked.token) is True
    assert (
        resolve_session_record(
            session, revoked.token, ttl_seconds=3600, max_age_seconds=MAX_AGE, touch=False
        )
        is None
    )

    expired = create_session(
        session, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=MAX_AGE
    )
    expired_row = session.get(LoginSession, expired.token_hash)
    assert expired_row is not None
    expired_row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    session.commit()
    assert (
        resolve_session_record(
            session, expired.token, ttl_seconds=3600, max_age_seconds=MAX_AGE, touch=False
        )
        is None
    )

    inactive = _user(session, email="inactive@example.com", active=False)
    disabled = create_session(
        session, inactive, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=MAX_AGE
    )
    assert (
        resolve_session_record(
            session, disabled.token, ttl_seconds=3600, max_age_seconds=MAX_AGE, touch=False
        )
        is None
    )


def test_revoke_user_sessions(db: tuple[Session, sessionmaker[Session]]) -> None:
    session, _factory = db
    user = _user(session)
    first = create_session(
        session, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=MAX_AGE
    )
    create_session(session, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=MAX_AGE)

    assert revoke_user_sessions(session, user.id) == 2
    assert revoke_user_sessions(session, user.id) == 0
    assert resolve_session(session, first.token, ttl_seconds=3600, max_age_seconds=MAX_AGE) is None


def _build_app(factory: sessionmaker[Session], settings: Settings) -> FastAPI:
    app = FastAPI()
    app.state.settings = settings

    def override_db() -> Iterator[Session]:
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db

    @app.exception_handler(ApiError)
    async def api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc.status_code, exc.code, exc.message, exc.params)

    @app.get("/me")
    def me(request: Request, user: Annotated[User, Depends(get_current_user)]) -> dict[str, object]:
        return {
            "email": user.email,
            "role": user.role,
            "state_user": request.state.user.email,
            "has_session": request.state.session is not None,
        }

    return app


def test_get_current_user_with_valid_cookie(
    db: tuple[Session, sessionmaker[Session]], tmp_path: Path
) -> None:
    session, factory = db
    user = _user(session)
    record = create_session(
        session, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=MAX_AGE
    )
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'hub.db'}")
    client = TestClient(_build_app(factory, settings))
    client.cookies.set(SESSION_COOKIE, record.token)

    response = client.get("/me")

    assert response.status_code == 200
    assert response.json() == {
        "email": user.email,
        "role": "admin",
        "state_user": user.email,
        "has_session": True,
    }


def test_get_current_user_without_cookie(
    db: tuple[Session, sessionmaker[Session]], tmp_path: Path
) -> None:
    _session, factory = db
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'hub.db'}")
    client = TestClient(_build_app(factory, settings))

    response = client.get("/me")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "web.unauthorized"


def test_get_current_user_with_expired_cookie(
    db: tuple[Session, sessionmaker[Session]], tmp_path: Path
) -> None:
    session, factory = db
    user = _user(session)
    record = create_session(
        session, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=MAX_AGE
    )
    row = session.get(LoginSession, record.token_hash)
    assert row is not None
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    session.commit()
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'hub.db'}")
    client = TestClient(_build_app(factory, settings))
    client.cookies.set(SESSION_COOKIE, record.token)

    response = client.get("/me")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "web.unauthorized"
