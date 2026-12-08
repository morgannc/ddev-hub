"""Unit tests for hub_web.cli on a temporary SQLite database.

No test here calls Docker or ddev: the CLI functions receive a session bound
to a temporary file and passwords are supplied through an in-memory stdin.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from io import StringIO
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from hub_web import cli
from hub_web.auth import create_session, verify_password
from hub_web.config import Settings
from hub_web.db import create_all, create_engine_from_settings
from hub_web.errors import ApiError
from hub_web.models import Session as LoginSession
from hub_web.models import User

PASSWORD = "a sufficiently long secret"
NEW_PASSWORD = "another long enough secret"
OTHER_PASSWORD = "completely different value"


@pytest.fixture()
def db(tmp_path: Path) -> Iterator[Session]:
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'hub.db'}")
    engine = create_engine_from_settings(settings)
    create_all(engine)
    factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _create(session: Session, email: str = "admin@example.com", **overrides: object) -> User:
    values: dict[str, object] = {
        "email": email,
        "name": None,
        "password": PASSWORD,
        "role": "admin",
        "language": "en",
    }
    values.update(overrides)
    return cli.create_user(
        session,
        email=str(values["email"]),
        name=values["name"] if isinstance(values["name"], str) else None,
        password=str(values["password"]),
        role=str(values["role"]),
        language=str(values["language"]),
    )


def _login_session(session: Session, user: User, token: str) -> LoginSession:
    return create_session(
        session,
        user,
        ip="127.0.0.1",
        user_agent="pytest",
        ttl_seconds=3600,
        max_age_seconds=7 * 24 * 3600,
    ).session


@contextmanager
def _scope(session: Session, settings: Settings | None = None) -> Iterator[Session]:
    yield session


def _patch_scope(monkeypatch: pytest.MonkeyPatch, session: Session) -> None:
    monkeypatch.setattr(cli, "session_scope", lambda settings=None: _scope(session, settings))


def test_create_admin_and_viewer_defaults(db: Session) -> None:
    admin = cli.create_user(
        db,
        email="Admin@Example.COM",
        name=None,
        password=PASSWORD,
        role="admin",
        language="en",
    )
    viewer = _create(db, email="viewer@example.com", role="viewer", language="fr")

    assert admin.email == "admin@example.com"
    assert admin.name == "admin"
    assert admin.role == "admin"
    assert admin.active is True
    assert admin.must_change_password is False
    assert admin.last_login_at is None
    assert admin.password_hash.startswith("$argon2id$")
    assert verify_password(admin.password_hash, PASSWORD) is True
    assert viewer.role == "viewer"
    assert viewer.language == "fr"
    assert viewer.name == "viewer"


def test_custom_name_is_used(db: Session) -> None:
    user = _create(db, name="Hub Admin")

    assert user.name == "Hub Admin"


def test_duplicate_email_is_case_insensitive(db: Session) -> None:
    _create(db, email="admin@example.com")

    with pytest.raises(cli.UserExistsError, match="already exists"):
        _create(db, email="ADMIN@example.com")

    assert db.scalar(select(func.count()).select_from(User)) == 1


def test_invalid_email_is_rejected(db: Session) -> None:
    with pytest.raises(cli.CliError, match="invalid email"):
        _create(db, email="not-an-email")

    assert db.scalar(select(func.count()).select_from(User)) == 0


def test_invalid_password_is_rejected(db: Session) -> None:
    with pytest.raises(ApiError):
        _create(db, password="too-short")


def test_invalid_role_and_language_are_rejected(db: Session) -> None:
    with pytest.raises(cli.CliError, match="invalid role"):
        _create(db, role="developer")
    with pytest.raises(cli.CliError, match="invalid language"):
        _create(db, language="es")


def test_set_password_updates_hash_and_revokes_sessions(db: Session) -> None:
    user = _create(db)
    first = _login_session(db, user, "first-token")
    second = _login_session(db, user, "second-token")
    previous_hash = user.password_hash

    updated = cli.set_password(db, "ADMIN@example.com", NEW_PASSWORD)

    assert updated.id == user.id
    assert updated.password_hash != previous_hash
    assert updated.password_hash.startswith("$argon2id$")
    assert verify_password(updated.password_hash, NEW_PASSWORD) is True
    assert verify_password(updated.password_hash, PASSWORD) is False
    assert updated.must_change_password is False
    db.refresh(first)
    db.refresh(second)
    assert first.revoked_at is not None
    assert second.revoked_at is not None


def test_set_active_disables_and_revokes_then_reenables(db: Session) -> None:
    user = _create(db)
    login = _login_session(db, user, "token")

    disabled = cli.set_active(db, "admin@example.com", False)
    assert disabled.active is False
    db.refresh(login)
    assert login.revoked_at is not None

    enabled = cli.set_active(db, "admin@example.com", True)
    assert enabled.active is True


def test_set_password_requires_an_existing_user(db: Session) -> None:
    with pytest.raises(cli.UserNotFoundError, match="not found"):
        cli.set_password(db, "ghost@example.com", NEW_PASSWORD)


def test_list_users_is_sorted_and_has_no_hash(db: Session) -> None:
    _create(db, email="c@example.com", role="viewer")
    _create(db, email="a@example.com")
    _create(db, email="b@example.com", role="viewer")

    rows = cli.list_users(db)

    assert [row.email for row in rows] == ["a@example.com", "b@example.com", "c@example.com"]
    assert all(not hasattr(row, "password_hash") for row in rows)

    output = StringIO()
    cli._print_users(rows, output)
    rendered = output.getvalue()
    assert "a@example.com" in rendered
    assert "password_hash" not in rendered
    assert "$argon2id$" not in rendered


def test_read_password_accepts_two_matching_stdin_lines() -> None:
    stdin = StringIO(f"{PASSWORD}\n{PASSWORD}\n")

    assert cli.read_password(stdin) == PASSWORD


def test_read_password_rejects_mismatched_lines() -> None:
    stdin = StringIO(f"{PASSWORD}\n{OTHER_PASSWORD}\n")

    with pytest.raises(cli.CliError, match="do not match"):
        cli.read_password(stdin)


def test_read_password_rejects_a_single_line() -> None:
    with pytest.raises(cli.CliError, match="confirmation is missing"):
        cli.read_password(StringIO(f"{PASSWORD}\n"))


def test_session_scope_reports_missing_schema(tmp_path: Path) -> None:
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'empty.db'}")
    Path(tmp_path / "empty.db").touch()

    with pytest.raises(cli.CliError, match="not initialised"), cli.session_scope(settings):
        pass

    missing = Settings(database_url=f"sqlite:///{tmp_path / 'absent.db'}")
    with pytest.raises(cli.CliError, match="not initialised"), cli.session_scope(missing):
        pass


def test_main_adduser_reads_stdin_and_never_prints_password(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _patch_scope(monkeypatch, db)

    code = cli.main(
        ["adduser", "New@Example.com", "--admin", "--name", "New User", "--language", "fr"],
        stdin=StringIO(f"{NEW_PASSWORD}\n{NEW_PASSWORD}\n"),
    )

    captured = capsys.readouterr()
    assert code == 0
    assert "Created admin new@example.com." in captured.out
    assert NEW_PASSWORD not in captured.out
    assert NEW_PASSWORD not in captured.err
    user = db.scalar(select(User).where(User.email == "new@example.com"))
    assert user is not None
    assert user.role == "admin"
    assert user.name == "New User"
    assert user.language == "fr"


def test_main_adduser_joins_split_display_name(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _patch_scope(monkeypatch, db)

    code = cli.main(
        ["adduser", "split@example.com", "--name", "Split", "Name"],
        stdin=StringIO(f"{NEW_PASSWORD}\n{NEW_PASSWORD}\n"),
    )

    captured = capsys.readouterr()
    assert code == 0
    assert "Created viewer split@example.com." in captured.out
    user = db.scalar(select(User).where(User.email == "split@example.com"))
    assert user is not None
    assert user.name == "Split Name"


def test_main_adduser_duplicate_exits_one(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _create(db, email="admin@example.com")
    _patch_scope(monkeypatch, db)

    code = cli.main(
        ["adduser", "admin@example.com"],
        stdin=StringIO(f"{NEW_PASSWORD}\n{NEW_PASSWORD}\n"),
    )

    captured = capsys.readouterr()
    assert code == 1
    assert "already exists" in captured.err


def test_main_adduser_password_mismatch_exits_one(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _patch_scope(monkeypatch, db)

    code = cli.main(
        ["adduser", "new@example.com"],
        stdin=StringIO(f"{NEW_PASSWORD}\n{OTHER_PASSWORD}\n"),
    )

    captured = capsys.readouterr()
    assert code == 1
    assert "do not match" in captured.err
    assert db.scalar(select(func.count()).select_from(User)) == 0


def test_main_passwd_updates_and_revokes(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    user = _create(db)
    login = _login_session(db, user, "token")
    _patch_scope(monkeypatch, db)

    code = cli.main(
        ["passwd", "admin@example.com"],
        stdin=StringIO(f"{NEW_PASSWORD}\n{NEW_PASSWORD}\n"),
    )

    captured = capsys.readouterr()
    assert code == 0
    assert "Password updated for admin@example.com." in captured.out
    assert NEW_PASSWORD not in captured.out
    db.refresh(user)
    db.refresh(login)
    assert verify_password(user.password_hash, NEW_PASSWORD) is True
    assert login.revoked_at is not None


def test_main_users_lists_and_disables(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    user = _create(db)
    _patch_scope(monkeypatch, db)

    code = cli.main(["users", "--disable", "admin@example.com"])

    captured = capsys.readouterr()
    assert code == 0
    assert "Disabled admin@example.com." in captured.out
    assert "EMAIL" in captured.out
    assert "admin@example.com" in captured.out
    assert "false" in captured.out
    db.refresh(user)
    assert user.active is False


def test_main_users_enables(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    user = _create(db)
    cli.set_active(db, user.email, False)
    _patch_scope(monkeypatch, db)

    code = cli.main(["users", "--enable", "admin@example.com"])

    captured = capsys.readouterr()
    assert code == 0
    assert "Enabled admin@example.com." in captured.out
    db.refresh(user)
    assert user.active is True
