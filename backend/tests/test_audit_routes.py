"""Tests for the audit read API, CSV export and auth audit hooks.

Every test runs against a temporary SQLite database with an injected
``get_db`` override. Listing tests authenticate with a directly created
session so the only audit rows are the ones they seed; the login/logout tests
use the real ``/api/auth/*`` routes to exercise the production audit hooks.

No Docker, no ddev and no agent socket is touched.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from hub_web.auth import (
    CSRF_COOKIE,
    CSRF_HEADER,
    SESSION_COOKIE,
    create_session,
    hash_password,
)
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings, get_db
from hub_web.main import create_app
from hub_web.models import AuditEntry, User

PASSWORD = "correct horse battery"
BASE = datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC)


@dataclass
class Env:
    app: FastAPI
    client: TestClient
    factory: sessionmaker[Session]


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[Env]:
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        session_ttl_seconds=3600,
        public_url="http://hub.test",
        cookie_secure=None,
    )
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)
    application = create_app(settings)

    def override_db() -> Iterator[Session]:
        session = factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = override_db
    client = TestClient(application)
    try:
        yield Env(app=application, client=client, factory=factory)
    finally:
        client.close()
        engine.dispose()


def _seed_user(
    env: Env,
    *,
    email: str = "admin@example.com",
    role: str = "admin",
    active: bool = True,
) -> int:
    with env.factory() as db:
        user = User(
            email=email.lower(),
            name=email.split("@")[0],
            password_hash=hash_password(PASSWORD),
            role=role,
            language="en",
            active=active,
            must_change_password=False,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return int(user.id)


def _authenticated(env: Env, user_id: int) -> TestClient:
    """Return a client authenticated via a direct session, not ``/login``."""
    with env.factory() as db:
        user = db.get(User, user_id)
        assert user is not None
        record = create_session(
            db, user, ip="", user_agent="", ttl_seconds=3600, max_age_seconds=7 * 24 * 3600
        )
        token = record.token
    client = TestClient(env.app)
    client.cookies.set(SESSION_COOKIE, token)
    return client


def _seed_audit(
    env: Env,
    *,
    at: datetime,
    action: str,
    user_id: int | None = None,
    ip: str = "203.0.113.10",
    target: str = "project-x",
    result: str = "success",
    details: dict[str, object] | None = None,
) -> int:
    with env.factory() as db:
        entry = AuditEntry(
            at=at,
            user_id=user_id,
            ip=ip,
            action=action,
            target=target,
            result=result,
            details=dict(details or {}),
        )
        db.add(entry)
        db.commit()
        db.refresh(entry)
        return int(entry.id)


def _audit_rows(env: Env) -> list[AuditEntry]:
    with env.factory() as db:
        return list(db.scalars(select(AuditEntry).order_by(AuditEntry.id)).all())


def test_list_entries_sorted_descending_with_total_and_email(env: Env) -> None:
    admin_id = _seed_user(env)
    first = _seed_audit(
        env, at=BASE, action="user.create", user_id=admin_id, details={"role": "viewer"}
    )
    second = _seed_audit(
        env, at=BASE + timedelta(minutes=5), action="user.delete", user_id=admin_id
    )
    third = _seed_audit(
        env, at=BASE + timedelta(minutes=10), action="auth.login", user_id=None, ip="198.51.100.1"
    )

    response = _authenticated(env, admin_id).get("/api/audit")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 3
    assert [entry["id"] for entry in body["entries"]] == [third, second, first]
    assert body["entries"][0]["user_email"] is None
    assert body["entries"][1]["user_email"] == "admin@example.com"
    assert body["entries"][2]["details"] == {"role": "viewer"}
    assert body["entries"][2]["at"].endswith(("+00:00", "Z"))
    assert set(body["entries"][2]) == {
        "id",
        "at",
        "user_id",
        "user_email",
        "ip",
        "action",
        "target",
        "result",
        "details",
    }


def test_list_filters_from_and_to_are_inclusive(env: Env) -> None:
    admin_id = _seed_user(env)
    _seed_audit(env, at=BASE, action="a")
    middle = _seed_audit(env, at=BASE + timedelta(hours=1), action="b")
    last = _seed_audit(env, at=BASE + timedelta(hours=2), action="c")

    response = _authenticated(env, admin_id).get(
        "/api/audit",
        params={
            "from": (BASE + timedelta(hours=1)).isoformat(),
            "to": (BASE + timedelta(hours=2)).isoformat(),
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 2
    assert [entry["id"] for entry in body["entries"]] == [last, middle]


def test_list_user_filter_by_id_and_case_insensitive_email(env: Env) -> None:
    admin_id = _seed_user(env)
    viewer_id = _seed_user(env, email="viewer@example.com", role="viewer")
    _seed_audit(env, at=BASE, action="user.create", user_id=admin_id)
    viewer_entry = _seed_audit(
        env, at=BASE + timedelta(minutes=1), action="auth.login", user_id=viewer_id
    )
    _seed_audit(env, at=BASE + timedelta(minutes=2), action="auth.login", user_id=None)

    client = _authenticated(env, admin_id)
    by_id = client.get("/api/audit", params={"user": str(viewer_id)})
    by_email = client.get("/api/audit", params={"user": "VIEWER@example.com"})

    assert by_id.status_code == 200, by_id.text
    assert [entry["id"] for entry in by_id.json()["entries"]] == [viewer_entry]
    assert by_email.status_code == 200, by_email.text
    assert [entry["id"] for entry in by_email.json()["entries"]] == [viewer_entry]


def test_list_action_filter_is_exact(env: Env) -> None:
    admin_id = _seed_user(env)
    wanted = _seed_audit(env, at=BASE, action="user.create")
    _seed_audit(env, at=BASE + timedelta(minutes=1), action="user.create.extra")

    response = _authenticated(env, admin_id).get("/api/audit", params={"action": "user.create"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1
    assert [entry["id"] for entry in body["entries"]] == [wanted]


def test_list_limit_and_offset_keep_full_total(env: Env) -> None:
    admin_id = _seed_user(env)
    ids = [
        _seed_audit(env, at=BASE + timedelta(minutes=index), action="event") for index in range(5)
    ]

    response = _authenticated(env, admin_id).get("/api/audit", params={"limit": 2, "offset": 1})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 5
    assert [entry["id"] for entry in body["entries"]] == [ids[3], ids[2]]


@pytest.mark.parametrize(
    "params",
    [
        {
            "from": (BASE + timedelta(hours=1)).isoformat(),
            "to": BASE.isoformat(),
        },
        {"limit": 0},
        {"limit": 1001},
        {"offset": -1},
    ],
)
def test_list_validation_errors_return_422(env: Env, params: dict[str, object]) -> None:
    admin_id = _seed_user(env)

    response = _authenticated(env, admin_id).get("/api/audit", params=params)

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "web.validation_error"


def test_list_requires_authentication(env: Env) -> None:
    response = TestClient(env.app).get("/api/audit")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "web.unauthorized"


def test_list_forbidden_for_viewer(env: Env) -> None:
    viewer_id = _seed_user(env, email="viewer@example.com", role="viewer")

    response = _authenticated(env, viewer_id).get("/api/audit")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "web.forbidden"


def test_csv_export_structure_order_and_filters(env: Env) -> None:
    admin_id = _seed_user(env)
    older = _seed_audit(
        env,
        at=BASE,
        action="user.create",
        user_id=admin_id,
        details={"role": "admin"},
    )
    newer = _seed_audit(
        env,
        at=BASE + timedelta(minutes=10),
        action="user.delete",
        user_id=admin_id,
        details={"fields": ["role"]},
    )
    _seed_audit(env, at=BASE + timedelta(minutes=20), action="settings.update")

    response = _authenticated(env, admin_id).get(
        "/api/audit/export.csv", params={"action": "user.create"}
    )

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert response.headers["content-disposition"] == 'attachment; filename="ddev-hub-audit.csv"'
    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows[0] == [
        "at",
        "user_id",
        "user_email",
        "ip",
        "action",
        "target",
        "result",
        "details",
    ]
    assert len(rows) == 2
    assert rows[1][2] == "admin@example.com"
    assert rows[1][4] == "user.create"
    assert rows[1][7] == '{"role":"admin"}'
    assert json.loads(rows[1][7]) == {"role": "admin"}
    assert PASSWORD not in response.text
    assert "password" not in response.text.lower()

    unfiltered = _authenticated(env, admin_id).get("/api/audit/export.csv")
    assert unfiltered.status_code == 200, unfiltered.text
    unfiltered_rows = list(csv.reader(io.StringIO(unfiltered.text)))
    assert [row[0] for row in unfiltered_rows[1:]] == [
        older_at.isoformat()
        for older_at in (BASE, BASE + timedelta(minutes=10), BASE + timedelta(minutes=20))
    ]
    assert older < newer


def _export_rows(env: Env, admin_id: int, **params: str) -> list[list[str]]:
    response = _authenticated(env, admin_id).get("/api/audit/export.csv", params=params)
    assert response.status_code == 200, response.text
    return list(csv.reader(io.StringIO(response.text)))


def test_csv_export_neutralises_formula_in_failed_login_target(env: Env) -> None:
    admin_id = _seed_user(env)

    failed = env.client.post(
        "/api/auth/login",
        json={"email": "=1+1", "password": "wrong password"},
    )
    assert failed.status_code == 401

    rows = _export_rows(env, admin_id, action="auth.login")
    assert len(rows) == 2
    assert rows[1][5] == "'=1+1"

    api = _authenticated(env, admin_id).get("/api/audit")
    assert api.status_code == 200, api.text
    assert any(entry["target"] == "=1+1" for entry in api.json()["entries"])


@pytest.mark.parametrize("char", ["=", "+", "-", "@", "\t", "\r"])
def test_csv_export_prefixes_dangerous_leading_characters(env: Env, char: str) -> None:
    admin_id = _seed_user(env)
    dangerous = f"{char}1+1"
    _seed_audit(
        env,
        at=BASE,
        action=dangerous,
        target=dangerous,
        result=dangerous,
        ip=dangerous,
    )

    rows = _export_rows(env, admin_id)

    assert rows[1][3] == "'" + dangerous
    assert rows[1][4] == "'" + dangerous
    assert rows[1][5] == "'" + dangerous
    assert rows[1][6] == "'" + dangerous


def test_csv_export_prefixes_dangerous_user_email(env: Env) -> None:
    admin_id = _seed_user(env)
    dangerous_id = _seed_user(env, email="=1+1@example.com")
    _seed_audit(env, at=BASE, action="user.create", user_id=dangerous_id)

    rows = _export_rows(env, admin_id)

    assert rows[1][2] == "'=1+1@example.com"


def test_csv_export_leaves_benign_text_unchanged(env: Env) -> None:
    admin_id = _seed_user(env)
    _seed_audit(
        env,
        at=BASE,
        action="auth.login",
        user_id=admin_id,
        ip="203.0.113.10",
        target="alpha",
        result="failure",
        details={"reason": "invalid_credentials"},
    )

    rows = _export_rows(env, admin_id)

    assert len(rows) == 2
    assert rows[1][2] == "admin@example.com"
    assert rows[1][3] == "203.0.113.10"
    assert rows[1][4] == "auth.login"
    assert rows[1][5] == "alpha"
    assert rows[1][6] == "failure"
    assert rows[1][7] == '{"reason":"invalid_credentials"}'


def test_csv_export_requires_authentication_and_admin(env: Env) -> None:
    viewer_id = _seed_user(env, email="viewer@example.com", role="viewer")

    anonymous = TestClient(env.app).get("/api/audit/export.csv")
    viewer = _authenticated(env, viewer_id).get("/api/audit/export.csv")

    assert anonymous.status_code == 401
    assert viewer.status_code == 403


def test_login_success_writes_audit_row(env: Env) -> None:
    admin_id = _seed_user(env)

    response = env.client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": PASSWORD},
        headers={"X-Real-IP": "203.0.113.20"},
    )

    assert response.status_code == 200, response.text
    rows = [row for row in _audit_rows(env) if row.action == "auth.login"]
    assert len(rows) == 1
    row = rows[0]
    assert row.result == "success"
    assert row.target == "admin@example.com"
    assert row.user_id == admin_id
    assert row.ip == "203.0.113.20"
    assert row.details == {"role": "admin"}
    assert PASSWORD not in json.dumps(row.details)


def test_login_failure_writes_audit_rows(env: Env) -> None:
    admin_id = _seed_user(env)

    wrong = env.client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": "wrong password"},
    )
    unknown = env.client.post(
        "/api/auth/login",
        json={"email": "nobody@example.com", "password": PASSWORD},
    )

    assert wrong.status_code == 401
    assert unknown.status_code == 401
    rows = [row for row in _audit_rows(env) if row.action == "auth.login"]
    assert len(rows) == 2
    assert rows[0].result == "failure"
    assert rows[0].target == "admin@example.com"
    assert rows[0].user_id == admin_id
    assert rows[0].details == {"reason": "invalid_credentials"}
    assert rows[1].result == "failure"
    assert rows[1].target == "nobody@example.com"
    assert rows[1].user_id is None
    assert PASSWORD not in json.dumps([row.details for row in rows])


def test_login_rate_limit_writes_audit_row(env: Env) -> None:
    _seed_user(env)
    headers = {"X-Real-IP": "203.0.113.30"}

    for _ in range(5):
        response = env.client.post(
            "/api/auth/login",
            json={"email": "admin@example.com", "password": "wrong"},
            headers=headers,
        )
        assert response.status_code == 401

    blocked = env.client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": PASSWORD},
        headers=headers,
    )

    assert blocked.status_code == 429
    rows = [row for row in _audit_rows(env) if row.action == "auth.login"]
    assert len(rows) == 6
    last = rows[-1]
    assert last.result == "rate_limited"
    assert last.target == "admin@example.com"
    assert last.user_id is None
    assert last.details == {}
    assert last.ip == "203.0.113.30"


def test_logout_writes_audit_row(env: Env) -> None:
    admin_id = _seed_user(env)

    login = env.client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    csrf = env.client.cookies.get(CSRF_COOKIE)
    assert csrf is not None

    logout = env.client.post("/api/auth/logout", headers={CSRF_HEADER: csrf})

    assert logout.status_code == 204
    rows = [row for row in _audit_rows(env) if row.action == "auth.logout"]
    assert len(rows) == 1
    row = rows[0]
    assert row.result == "success"
    assert row.target == "admin@example.com"
    assert row.user_id == admin_id
    assert row.details == {}
