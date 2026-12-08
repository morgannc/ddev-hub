"""Authentication endpoints: login, logout and the current-user probe.

The HTTP surface is deliberately thin: password verification, opaque session
tokens, CSRF double-submit and the fixed role matrix live in
:mod:`hub_web.auth`. This module only coordinates them, applies the login rate
limiter and writes the cookies described in SPECS §7.4.

Invariants:

- login never reveals whether an email exists: unknown, inactive and wrong
  password all produce the same 401 ``web.invalid_credentials``, and an argon2
  verification always runs (against a dummy hash for unknown or inactive
  accounts) so response timing cannot be used to enumerate accounts;
- the CSRF token is only delivered in the non-HttpOnly ``hub_csrf`` cookie,
  never duplicated in the JSON body;
- authenticated responses carry ``Cache-Control: no-store`` so a proxy or the
  browser never replays another user's identity.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from ..audit import record_audit
from ..auth import (
    DUMMY_PASSWORD_HASH,
    PERMISSIONS,
    LoginRateLimiter,
    clear_auth_cookies,
    create_session,
    require_csrf,
    role_permissions,
    set_auth_cookies,
    verify_password,
)
from ..config import Settings, get_settings
from ..db import get_db
from ..dependencies import (
    client_ip,
    get_current_user,
    get_ip_rate_limiter,
    get_optional_user,
    get_rate_limiter,
)
from ..errors import INVALID_CREDENTIALS, RATE_LIMITED, ApiError, error_response
from ..models import Session as LoginSession
from ..models import User

LOGIN_RATE_LIMIT_RETRY_AFTER = 900

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    """Credentials accepted by ``POST /api/auth/login``.

    The password bounds are deliberately loose (1..1024): the 12-character
    policy applies when a password is *set*, never here, so login does not
    disclose it.
    """

    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=1024)

    @field_validator("email")
    @classmethod
    def _normalise_email(cls, value: str) -> str:
        normalised = value.strip().lower()
        if not normalised:
            raise ValueError("email must not be blank")
        return normalised


class UserPublic(BaseModel):
    """The subset of a user record exposed to the browser."""

    id: int
    email: str
    name: str
    role: str
    language: str
    active: bool
    must_change_password: bool


class MeResponse(BaseModel):
    """Identity, permissions and first-run information for the frontend."""

    user: UserPublic | None
    role: str | None
    permissions: list[str]
    must_change_password: bool
    has_admin: bool
    default_language: str


LoginResponse = MeResponse


class AuthResponse(JSONResponse):
    """A JSON identity response that must never be cached."""

    def __init__(self, payload: MeResponse, status_code: int = 200) -> None:
        super().__init__(content=payload.model_dump(), status_code=status_code)
        self.headers["Cache-Control"] = "no-store"


def _settings(request: Request) -> Settings:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    return settings if settings is not None else get_settings()


def is_secure_request(request: Request, settings: Settings) -> bool:
    """Whether the auth cookies must carry ``Secure``.

    Precedence: an explicit ``HUB_COOKIE_SECURE`` wins; otherwise an HTTPS
    ``HUB_PUBLIC_URL`` is authoritative (nginx is the only entry point);
    otherwise the request is secure when the proxy forwarded HTTPS or the
    connection itself is HTTPS.
    """
    if settings.cookie_secure is not None:
        return settings.cookie_secure
    if settings.public_url.strip().lower().startswith("https://"):
        return True
    forwarded = request.headers.get("x-forwarded-proto", "")
    proto = forwarded.split(",", 1)[0].strip().lower()
    return proto == "https" or request.url.scheme == "https"


def has_admin(db: DbSession) -> bool:
    """Whether at least one admin account exists (inactive ones included)."""
    total = db.scalar(select(func.count()).select_from(User).where(User.role == "admin"))
    return (total or 0) > 0


def permissions_for(role: str) -> list[str]:
    """Return the granted permissions in the stable SPECS §7.4 order."""
    granted = role_permissions(role)
    return [permission for permission in PERMISSIONS if permission in granted]


def serialize_user(user: User) -> UserPublic:
    """Map an ORM user to its public representation."""
    return UserPublic(
        id=user.id,
        email=user.email,
        name=user.name,
        role=user.role,
        language=user.language,
        active=user.active,
        must_change_password=user.must_change_password,
    )


def _identity(db: DbSession, user: User | None, settings: Settings) -> MeResponse:
    """Build the identity payload shared by login and ``/me``."""
    if user is None:
        return MeResponse(
            user=None,
            role=None,
            permissions=[],
            must_change_password=False,
            has_admin=has_admin(db),
            default_language=settings.default_language,
        )
    return MeResponse(
        user=serialize_user(user),
        role=user.role,
        permissions=permissions_for(user.role),
        must_change_password=user.must_change_password,
        has_admin=has_admin(db),
        default_language=settings.default_language,
    )


@router.post("/login", response_model=MeResponse)
def login(
    request: Request,
    credentials: LoginRequest,
    db: Annotated[DbSession, Depends(get_db)],
    limiter: Annotated[LoginRateLimiter, Depends(get_rate_limiter)],
    ip_limiter: Annotated[LoginRateLimiter, Depends(get_ip_rate_limiter)],
    ip: Annotated[str, Depends(client_ip)],
) -> JSONResponse:
    """Authenticate a user and install the session and CSRF cookies.

    Two independent limits are counted atomically before the database lookup
    and the password verification: one per ``ip|email`` pair and one per IP
    alone (so a password-spraying attack across many emails is bounded too).
    A blocked request never reaches the database or argon2. A successful login
    resets both keys. There is no CSRF check here: the user has no session yet.

    Exactly one argon2 verification runs per attempt. When the user is missing
    or inactive the check uses :data:`hub_web.auth.DUMMY_PASSWORD_HASH`, so the
    work (and therefore the response time) does not reveal whether an account
    exists; the outcome is invalid in both cases.
    """
    pair_key = limiter.key(ip, credentials.email)
    # Both attempts are counted, and counted before verification, so parallel
    # requests cannot all pass the check before the first failure is recorded.
    ip_allowed = ip_limiter.try_acquire(ip)
    pair_allowed = limiter.try_acquire(pair_key)
    if not ip_allowed or not pair_allowed:
        record_audit(
            db,
            user_id=None,
            ip=ip,
            action="auth.login",
            target=credentials.email,
            result="rate_limited",
            details={},
        )
        response = error_response(429, RATE_LIMITED, "too many login attempts")
        response.headers["Retry-After"] = str(LOGIN_RATE_LIMIT_RETRY_AFTER)
        return response

    user = db.scalar(select(User).where(func.lower(User.email) == credentials.email))
    # Always verify exactly one argon2 hash: an unknown or inactive account
    # uses the module dummy hash so the response time does not reveal whether
    # the email exists. The result is invalid in those two cases regardless.
    password_hash = user.password_hash if user is not None and user.active else DUMMY_PASSWORD_HASH
    verified = verify_password(password_hash, credentials.password)
    if user is None or not user.active or not verified:
        record_audit(
            db,
            user_id=user.id if user is not None else None,
            ip=ip,
            action="auth.login",
            target=credentials.email,
            result="failure",
            details={"reason": "invalid_credentials"},
        )
        raise ApiError(401, INVALID_CREDENTIALS, "invalid credentials")

    settings = _settings(request)
    limiter.reset(pair_key)
    ip_limiter.reset(ip)
    user.last_login_at = datetime.now(UTC)
    db.commit()

    record = create_session(
        db,
        user,
        ip=ip,
        user_agent=request.headers.get("user-agent", ""),
        ttl_seconds=settings.session_ttl_seconds,
        max_age_seconds=settings.session_max_age_seconds,
    )
    record_audit(
        db,
        user_id=user.id,
        ip=ip,
        action="auth.login",
        target=user.email,
        result="success",
        details={"role": user.role},
    )
    response = AuthResponse(_identity(db, user, settings))
    set_auth_cookies(
        response,
        record.token,
        record.csrf_token,
        secure=is_secure_request(request, settings),
        ttl_seconds=settings.session_ttl_seconds,
    )
    return response


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    _csrf: Annotated[None, Depends(require_csrf)],
    db: Annotated[DbSession, Depends(get_db)],
    ip: Annotated[str, Depends(client_ip)],
) -> Response:
    """Revoke the current session and expire both auth cookies.

    ``get_current_user`` runs first so a missing session is a 401; only an
    authenticated request can then fail CSRF validation with a 403.
    """
    login_session: LoginSession | None = getattr(request.state, "session", None)
    if login_session is not None:
        login_session.revoked_at = datetime.now(UTC)
        db.commit()

    record_audit(
        db,
        user_id=user.id,
        ip=ip,
        action="auth.logout",
        target=user.email,
        result="success",
    )

    response = Response(status_code=204)
    clear_auth_cookies(response)
    return response


@router.get("/me", response_model=MeResponse)
def me(
    request: Request,
    user: Annotated[User | None, Depends(get_optional_user)],
    db: Annotated[DbSession, Depends(get_db)],
) -> AuthResponse:
    """Return the current identity, or an anonymous payload with ``has_admin``.

    The login page reads ``has_admin`` to show the first-admin command, so an
    unauthenticated call is a 200 with ``user: null`` rather than a 401.
    ``default_language`` is always present so the frontend can apply the last
    fallback of the language precedence (SPECS §8.1).
    """
    return AuthResponse(_identity(db, user, _settings(request)))
