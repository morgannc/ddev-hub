"""Authentication primitives for the DDEV Hub web API.

This module owns password hashing (argon2id), opaque session tokens, CSRF
double-submit helpers, the in-memory login rate limiter and the fixed role
matrix from SPECS §7.4. It contains no FastAPI routes: the HTTP surface is
built in :mod:`hub_web.routes.auth` on top of these helpers.

Security invariants:

- a raw session token is returned to the caller exactly once and never
  persisted; the database only stores its SHA-256 hash;
- token and CSRF comparison are constant-time;
- no secret is ever logged here.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher as _Argon2PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession
from starlette.requests import Request
from starlette.responses import Response

from .errors import CSRF_INVALID, VALIDATION_ERROR, ApiError
from .models import Session as LoginSession
from .models import User

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 1024

SESSION_COOKIE = "hub_session"
CSRF_COOKIE = "hub_csrf"
CSRF_HEADER = "X-CSRF-Token"

# Minimum delay between two persisted ``last_seen_at`` / ``expires_at``
# refreshes of the same session. Every authenticated request resolves the
# session, so writing on each one would turn reads into SQLite commits.
SESSION_TOUCH_INTERVAL_SECONDS: float = 60.0

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

PERMISSIONS: list[str] = [
    "projects.view",
    "projects.logs",
    "projects.control",
    "projects.meta",
    "jobs.view",
    "jobs.cancel",
    "users.manage",
    "settings.manage",
    "audit.view",
]

VIEWER_PERMISSIONS: frozenset[str] = frozenset(
    {"projects.view", "projects.logs", "projects.control", "jobs.view"}
)

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "admin": frozenset(PERMISSIONS),
    "viewer": VIEWER_PERMISSIONS,
}


def role_permissions(role: str) -> frozenset[str]:
    """Return the immutable permission set for ``role`` (empty if unknown)."""
    return ROLE_PERMISSIONS.get(role, frozenset())


def has_permission(role: str, permission: str) -> bool:
    """Whether ``role`` grants ``permission``."""
    return permission in role_permissions(role)


class PasswordHasher:
    """Thin argon2id wrapper with the library defaults (SPECS §7.4)."""

    def __init__(self, hasher: _Argon2PasswordHasher | None = None) -> None:
        self._hasher = hasher if hasher is not None else _Argon2PasswordHasher()

    def hash(self, password: str) -> str:
        """Hash ``password`` with argon2id."""
        return self._hasher.hash(password)

    def verify(self, password_hash: str, password: str) -> bool:
        """Verify ``password`` against ``password_hash`` without raising."""
        try:
            return self._hasher.verify(password_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def needs_rehash(self, password_hash: str) -> bool:
        """Whether ``password_hash`` was produced with outdated parameters."""
        try:
            return self._hasher.check_needs_rehash(password_hash)
        except InvalidHashError:
            return True


_default_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    """Hash a password with the shared argon2id hasher."""
    return _default_hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Verify a password against its hash with the shared hasher."""
    return _default_hasher.verify(password_hash, password)


# A random password hashed once at import, never linked to a real account.
# Login verifies against it when the user is unknown or inactive so every
# attempt pays the same argon2 cost, preventing timing-based enumeration.
# It is never logged or returned to a client.
DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


def validate_password(password: str) -> None:
    """Enforce the only specified password rule: length bounds.

    Raises :class:`ApiError` 422 with ``web.validation_error`` and
    ``params={"field": "new_password"}``. No composition rule is added.
    """
    if len(password) < PASSWORD_MIN_LENGTH:
        raise ApiError(
            422,
            VALIDATION_ERROR,
            "password too short",
            {"field": "new_password", "min_length": PASSWORD_MIN_LENGTH},
        )
    if len(password) > PASSWORD_MAX_LENGTH:
        raise ApiError(
            422,
            VALIDATION_ERROR,
            "password too long",
            {"field": "new_password", "max_length": PASSWORD_MAX_LENGTH},
        )


def generate_secret(n: int = 32) -> str:
    """Return a URL-safe random secret of ``n`` bytes."""
    return secrets.token_urlsafe(n)


def generate_csrf_token() -> str:
    """Return a fresh CSRF token (32 bytes, URL-safe)."""
    return generate_secret(32)


def hash_token(token: str) -> str:
    """Return the SHA-256 hex digest used to store or look up a token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _as_utc(value: datetime) -> datetime:
    """Attach UTC to a naive datetime read back from SQLite."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True)
class SessionRecord:
    """A freshly created session: the raw token is exposed only here."""

    token: str
    csrf_token: str
    session: LoginSession

    @property
    def token_hash(self) -> str:
        return self.session.token_hash

    @property
    def expires_at(self) -> datetime:
        return _as_utc(self.session.expires_at)


def create_session(
    db: DbSession,
    user: User,
    *,
    ip: str,
    user_agent: str,
    ttl_seconds: int,
    max_age_seconds: int,
) -> SessionRecord:
    """Persist a new session and return its single-use raw token.

    Only the SHA-256 of the token is written to the database. ``expires_at``
    is ``now + ttl_seconds``, clamped to the absolute ``created_at +
    max_age_seconds`` deadline, and ``csrf_token`` is a fresh 32-byte secret.
    """
    token = generate_secret(32)
    csrf_token = generate_csrf_token()
    now = datetime.now(UTC)
    absolute_deadline = now + timedelta(seconds=max_age_seconds)
    sliding_deadline = now + timedelta(seconds=ttl_seconds)
    login = LoginSession(
        token_hash=hash_token(token),
        user_id=user.id,
        csrf_token=csrf_token,
        created_at=now,
        expires_at=min(sliding_deadline, absolute_deadline),
        last_seen_at=now,
        ip=ip[:45],
        user_agent=user_agent[:512],
    )
    db.add(login)
    db.commit()
    db.refresh(login)
    return SessionRecord(token=token, csrf_token=csrf_token, session=login)


def resolve_session_record(
    db: DbSession,
    token: str,
    *,
    ttl_seconds: int,
    max_age_seconds: int,
    touch: bool = True,
) -> tuple[LoginSession, User] | None:
    """Resolve a token to ``(session, user)`` or ``None``.

    A revoked session, a session older than ``max_age_seconds`` since
    ``created_at``, an expired session, a missing user or an inactive user all
    yield ``None``; the absolute age therefore wins over any sliding expiry.
    By default a valid session has ``last_seen_at`` and a sliding
    ``expires_at`` refreshed, but only once every
    :data:`SESSION_TOUCH_INTERVAL_SECONDS` so authenticated reads do not commit
    on every request. The sliding expiry is clamped to the absolute deadline.
    With ``touch=False`` every validity check still runs but the timestamps are
    left untouched and nothing is committed, so a periodic revalidation of an
    open stream never extends the session. This never raises for an unknown
    token.
    """
    if not token:
        return None
    login = db.get(LoginSession, hash_token(token))
    if login is None or login.revoked_at is not None:
        return None
    now = datetime.now(UTC)
    created_at = _as_utc(login.created_at)
    if now - created_at >= timedelta(seconds=max_age_seconds):
        return None
    if _as_utc(login.expires_at) <= now:
        return None
    user = db.get(User, login.user_id)
    if user is None or not user.active:
        return None
    last_seen_at = _as_utc(login.last_seen_at)
    if touch and (now - last_seen_at).total_seconds() > SESSION_TOUCH_INTERVAL_SECONDS:
        login.last_seen_at = now
        login.expires_at = min(
            now + timedelta(seconds=ttl_seconds),
            created_at + timedelta(seconds=max_age_seconds),
        )
        db.commit()
        db.refresh(login)
        db.refresh(user)
    return login, user


def resolve_session(
    db: DbSession,
    token: str,
    *,
    ttl_seconds: int,
    max_age_seconds: int,
) -> User | None:
    """Return the active user for ``token``, or ``None`` (never raises)."""
    record = resolve_session_record(
        db,
        token,
        ttl_seconds=ttl_seconds,
        max_age_seconds=max_age_seconds,
    )
    return record[1] if record is not None else None


def revoke_session(db: DbSession, token: str) -> bool:
    """Revoke the session for ``token``; return whether one was revoked."""
    login = db.get(LoginSession, hash_token(token))
    if login is None or login.revoked_at is not None:
        return False
    login.revoked_at = datetime.now(UTC)
    db.commit()
    return True


def revoke_user_sessions(db: DbSession, user_id: int) -> int:
    """Revoke every active session of a user and return how many were hit."""
    sessions = db.scalars(
        select(LoginSession).where(
            LoginSession.user_id == user_id,
            LoginSession.revoked_at.is_(None),
        )
    ).all()
    now = datetime.now(UTC)
    for login in sessions:
        login.revoked_at = now
    db.commit()
    return len(sessions)


def revoke_other_sessions(db: DbSession, user_id: int, keep_token_hash: str) -> int:
    """Revoke every active session of ``user_id`` except ``keep_token_hash``.

    Used after a password change so the current browser stays signed in while
    every other device is logged out. Returns how many sessions were revoked.
    """
    sessions = db.scalars(
        select(LoginSession).where(
            LoginSession.user_id == user_id,
            LoginSession.revoked_at.is_(None),
            LoginSession.token_hash != keep_token_hash,
        )
    ).all()
    now = datetime.now(UTC)
    for login in sessions:
        login.revoked_at = now
    db.commit()
    return len(sessions)


def csrf_matches(cookie: str | None, header: str | None) -> bool:
    """Constant-time comparison of the CSRF cookie and header."""
    if not cookie or not header:
        return False
    return secrets.compare_digest(cookie, header)


def set_auth_cookies(
    response: Response,
    session_token: str,
    csrf_token: str,
    *,
    secure: bool,
    ttl_seconds: int,
) -> None:
    """Set the session and CSRF cookies with the SPECS §7.4 attributes."""
    response.set_cookie(
        SESSION_COOKIE,
        session_token,
        max_age=ttl_seconds,
        path="/",
        secure=secure,
        httponly=True,
        samesite="strict",
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf_token,
        max_age=ttl_seconds,
        path="/",
        secure=secure,
        httponly=False,
        samesite="strict",
    )


def clear_auth_cookies(response: Response) -> None:
    """Expire both authentication cookies."""
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="strict")
    response.delete_cookie(CSRF_COOKIE, path="/", httponly=False, samesite="strict")


def require_csrf(request: Request) -> None:
    """Reject unsafe methods without matching CSRF cookie and header."""
    if request.method.upper() in SAFE_METHODS:
        return
    cookie = request.cookies.get(CSRF_COOKIE)
    header = request.headers.get(CSRF_HEADER)
    if not csrf_matches(cookie, header):
        raise ApiError(403, CSRF_INVALID, "csrf validation failed")


class LoginRateLimiter:
    """Thread-safe in-memory sliding-window limiter for login attempts.

    Login routes are synchronous, so Starlette runs them in its threadpool and
    several requests can check the limiter at the same time. Every mutation
    therefore happens under a :class:`threading.Lock`, and
    :meth:`try_acquire` counts the attempt before the caller verifies the
    password, so parallel requests cannot all pass the check first.

    Expired timestamps are pruned on every call and empty keys are dropped, so
    memory stays bounded by the number of distinct keys seen within one window.
    """

    def __init__(
        self,
        max_attempts: int = 5,
        window_seconds: float = 900.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}

    @staticmethod
    def key(ip: str, email: str) -> str:
        """Return the canonical ``ip|email`` limiter key."""
        return f"{ip}|{email.lower()}"

    def _purge_locked(self) -> None:
        """Drop timestamps older than the window. Caller holds the lock."""
        cutoff = self._clock() - self.window_seconds
        for key in list(self._failures):
            kept = [stamp for stamp in self._failures[key] if stamp > cutoff]
            if kept:
                self._failures[key] = kept
            else:
                del self._failures[key]

    def try_acquire(self, key: str) -> bool:
        """Count one attempt for ``key`` if the window still has room.

        Returns ``False`` without recording anything when ``key`` already has
        ``max_attempts`` attempts in the current window. A successful
        acquisition records the attempt immediately; the caller resets the key
        after a successful login.
        """
        with self._lock:
            self._purge_locked()
            stamps = self._failures.setdefault(key, [])
            if len(stamps) >= self.max_attempts:
                return False
            stamps.append(self._clock())
            return True

    def reset(self, key: str) -> None:
        """Forget every recorded attempt for ``key``."""
        with self._lock:
            self._failures.pop(key, None)
