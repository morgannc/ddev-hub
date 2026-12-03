"""Command-line user management for the DDEV Hub web API.

The ``hub-adduser``, ``hub-passwd`` and ``hub-users`` DDEV commands are thin
wrappers around this module. Passwords are read from the terminal (or from
stdin when it is not a TTY) and are never accepted as arguments, printed or
logged. The module opens the database configured by :class:`hub_web.config.Settings`
and never creates tables: migrations are an explicit, separate step.
"""

from __future__ import annotations

import argparse
import getpass
import re
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TextIO

from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .auth import hash_password, revoke_user_sessions, validate_password
from .config import Settings, get_settings
from .db import SessionLocal, configure_session_factory, create_engine_from_settings
from .errors import ApiError
from .models import User

VALID_ROLES = frozenset({"admin", "viewer"})
VALID_LANGUAGES = frozenset({"en", "fr"})

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_EMAIL_MAX_LENGTH = 320

_MISSING_DATABASE_MESSAGE = (
    "DDEV Hub database is not initialised; run 'ddev start' so migrations create it"
)


class CliError(Exception):
    """A user-facing CLI error that maps to exit code 1."""


class UserExistsError(CliError):
    """Raised when the requested email is already registered."""


class UserNotFoundError(CliError):
    """Raised when no user matches the requested email."""


@dataclass(frozen=True)
class UserSummary:
    """The columns printed by ``hub-users``; never contains the hash."""

    email: str
    name: str
    role: str
    active: bool
    must_change_password: bool
    last_login_at: datetime | None


def normalise_email(email: str) -> str:
    """Return the lower-cased email or raise :class:`CliError` if invalid."""
    normalised = email.strip().lower()
    if len(normalised) > _EMAIL_MAX_LENGTH or _EMAIL_RE.match(normalised) is None:
        raise CliError(f"invalid email address: {email}")
    return normalised


def _find_user(session: Session, email: str) -> User | None:
    return session.scalar(select(User).where(func.lower(User.email) == email))


def _require_user(session: Session, email: str) -> User:
    normalised = normalise_email(email)
    user = _find_user(session, normalised)
    if user is None:
        raise UserNotFoundError(f"user not found: {normalised}")
    return user


def _admin_count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(User).where(User.role == "admin")) or 0


def create_user(
    session: Session,
    *,
    email: str,
    name: str | None,
    password: str,
    role: str,
    language: str,
    must_change_password: bool = False,
) -> User:
    """Create a user, hash the password with argon2id and return the record.

    Emails are lower-cased; ``name`` defaults to the email local part. The
    password is validated with :func:`hub_web.auth.validate_password` (at
    least 12 characters). A duplicate email raises :class:`UserExistsError`.
    """
    normalised_email = normalise_email(email)
    normalised_role = role.strip().lower()
    normalised_language = language.strip().lower()
    if normalised_role not in VALID_ROLES:
        raise CliError(f"invalid role: {role} (expected admin or viewer)")
    if normalised_language not in VALID_LANGUAGES:
        raise CliError(f"invalid language: {language} (expected en or fr)")
    if _find_user(session, normalised_email) is not None:
        raise UserExistsError(f"user already exists: {normalised_email}")
    validate_password(password)

    resolved_name = (name or "").strip() or normalised_email.split("@", 1)[0]
    user = User(
        email=normalised_email,
        name=resolved_name,
        password_hash=hash_password(password),
        role=normalised_role,
        language=normalised_language,
        active=True,
        must_change_password=must_change_password,
        last_login_at=None,
    )
    session.add(user)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise UserExistsError(f"user already exists: {normalised_email}") from exc
    session.refresh(user)
    return user


def set_password(session: Session, email: str, password: str) -> User:
    """Replace a user's password, clear the flag and revoke every session."""
    user = _require_user(session, email)
    validate_password(password)
    user.password_hash = hash_password(password)
    user.must_change_password = False
    session.commit()
    revoke_user_sessions(session, user.id)
    session.refresh(user)
    return user


def set_active(session: Session, email: str, active: bool) -> User:
    """Activate or deactivate a user, revoking sessions when deactivating."""
    user = _require_user(session, email)
    user.active = active
    session.commit()
    if not active:
        revoke_user_sessions(session, user.id)
    session.refresh(user)
    return user


def list_users(session: Session) -> list[UserSummary]:
    """Return every user sorted by email, without password hashes."""
    users = session.scalars(select(User).order_by(func.lower(User.email), User.email)).all()
    return [
        UserSummary(
            email=user.email,
            name=user.name,
            role=user.role,
            active=user.active,
            must_change_password=user.must_change_password,
            last_login_at=user.last_login_at,
        )
        for user in users
    ]


def read_password(
    stdin: TextIO,
    *,
    prompt: str = "Password: ",
    confirm_prompt: str = "Confirm password: ",
) -> str:
    """Read a password twice and require the two entries to match.

    On a TTY :mod:`getpass` is used so the password never echoes. Otherwise
    exactly two lines are read from ``stdin`` (password then confirmation),
    which lets tests and CI pipe the value without a terminal.
    """
    if stdin.isatty():
        password = getpass.getpass(prompt)
        confirmation = getpass.getpass(confirm_prompt)
    else:
        password = stdin.readline()
        confirmation = stdin.readline()
        if confirmation == "":
            raise CliError("password confirmation is missing on stdin")
        password = password.rstrip("\r\n")
        confirmation = confirmation.rstrip("\r\n")
    if not password:
        raise CliError("password must not be empty")
    if password != confirmation:
        raise CliError("passwords do not match")
    return password


def _sqlite_path(settings: Settings) -> Path | None:
    prefix = "sqlite:///"
    if settings.database_url.startswith(prefix):
        raw = settings.database_url[len(prefix) :]
        if raw and raw != ":memory:":
            return Path(raw).expanduser()
    return None


@contextmanager
def session_scope(settings: Settings | None = None) -> Iterator[Session]:
    """Open a session on the configured database, checking the schema first."""
    resolved = settings if settings is not None else get_settings()
    path = _sqlite_path(resolved)
    if path is not None and not path.exists():
        raise CliError(_MISSING_DATABASE_MESSAGE)
    engine = create_engine_from_settings(resolved)
    try:
        if not inspect(engine).has_table("users"):
            raise CliError(_MISSING_DATABASE_MESSAGE)
        configure_session_factory(engine)
        session = SessionLocal()
        try:
            yield session
        finally:
            session.close()
    finally:
        engine.dispose()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hub", description="Manage DDEV Hub users.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    adduser = subparsers.add_parser("adduser", help="create a user")
    adduser.add_argument("email")
    adduser.add_argument("--admin", action="store_true", help="grant the admin role")
    adduser.add_argument(
        "--name",
        nargs="+",
        default=None,
        help="display name (default: email local part)",
    )
    adduser.add_argument("--language", choices=("en", "fr"), default="en")

    passwd = subparsers.add_parser("passwd", help="change a user password")
    passwd.add_argument("email")

    users = subparsers.add_parser("users", help="list users, optionally enable or disable one")
    group = users.add_mutually_exclusive_group()
    group.add_argument("--disable", metavar="EMAIL", help="deactivate a user")
    group.add_argument("--enable", metavar="EMAIL", help="reactivate a user")

    return parser


def _print_users(users: Sequence[UserSummary], stdout: TextIO) -> None:
    stdout.write("EMAIL\tNAME\tROLE\tACTIVE\tMUST_CHANGE_PASSWORD\tLAST_LOGIN_AT\n")
    for user in users:
        last_login = user.last_login_at.isoformat() if user.last_login_at is not None else "-"
        stdout.write(
            f"{user.email}\t{user.name}\t{user.role}\t"
            f"{str(user.active).lower()}\t{str(user.must_change_password).lower()}\t"
            f"{last_login}\n"
        )


def _resolve_name(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, list):
        return " ".join(str(part) for part in value)
    return str(value)


def _cmd_adduser(session: Session, args: argparse.Namespace, stdin: TextIO) -> int:
    password = read_password(stdin)
    user = create_user(
        session,
        email=str(args.email),
        name=_resolve_name(args.name),
        password=password,
        role="admin" if bool(args.admin) else "viewer",
        language=str(args.language),
    )
    print(f"Created {user.role} {user.email}.")
    if _admin_count(session) == 0:
        print("No admin account exists yet; run 'ddev hub-adduser <email> --admin'.")
    return 0


def _cmd_passwd(session: Session, args: argparse.Namespace, stdin: TextIO) -> int:
    password = read_password(stdin)
    user = set_password(session, str(args.email), password)
    print(f"Password updated for {user.email}.")
    return 0


def _cmd_users(session: Session, args: argparse.Namespace) -> int:
    disable = args.disable
    enable = args.enable
    if disable is not None:
        user = set_active(session, str(disable), False)
        print(f"Disabled {user.email}.")
    elif enable is not None:
        user = set_active(session, str(enable), True)
        print(f"Enabled {user.email}.")
    _print_users(list_users(session), sys.stdout)
    return 0


def main(argv: Sequence[str] | None = None, *, stdin: TextIO | None = None) -> int:
    """Entry point for ``python -m hub_web.cli``; returns a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    stream = sys.stdin if stdin is None else stdin
    try:
        with session_scope() as session:
            if args.command == "adduser":
                return _cmd_adduser(session, args, stream)
            if args.command == "passwd":
                return _cmd_passwd(session, args, stream)
            return _cmd_users(session, args)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ApiError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
