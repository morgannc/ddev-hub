"""FastAPI dependencies for authentication, permissions and rate limiting.

No route is registered here: these dependencies are wired into the auth
routes. Every dependency reads the session TTL and the shared rate limiter
from ``app.state`` so tests and the real lifespan share one instance.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from .auth import (
    PERMISSIONS,
    SESSION_COOKIE,
    LoginRateLimiter,
    has_permission,
    resolve_session_record,
)
from .config import Settings, get_settings
from .db import get_db
from .errors import FORBIDDEN, UNAUTHORIZED, ApiError
from .middleware import get_client_ip
from .models import Session as LoginSession
from .models import User


def _settings(request: Request) -> Settings:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    return settings if settings is not None else get_settings()


def _lookup(
    request: Request,
    db: Session,
) -> tuple[LoginSession, User] | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    settings = _settings(request)
    return resolve_session_record(
        db,
        token,
        ttl_seconds=settings.session_ttl_seconds,
        max_age_seconds=settings.session_max_age_seconds,
    )


def get_current_user(request: Request, db: Annotated[Session, Depends(get_db)]) -> User:
    """Return the authenticated user or raise ``web.unauthorized`` (401)."""
    record = _lookup(request, db)
    if record is None:
        raise ApiError(401, UNAUTHORIZED, "authentication required")
    login, user = record
    request.state.user = user
    request.state.session = login
    return user


def get_optional_user(request: Request, db: Annotated[Session, Depends(get_db)]) -> User | None:
    """Return the authenticated user, or ``None`` when unauthenticated."""
    record = _lookup(request, db)
    if record is None:
        return None
    login, user = record
    request.state.user = user
    request.state.session = login
    return user


def require_admin(user: Annotated[User, Depends(get_current_user)]) -> User:
    """Require the admin role, otherwise raise ``web.forbidden`` (403)."""
    if user.role != "admin":
        raise ApiError(403, FORBIDDEN, "administrator role required")
    return user


def require_permission(permission: str) -> Callable[..., User]:
    """Build a dependency requiring ``permission`` of the current user."""
    if permission not in PERMISSIONS:
        raise ValueError(f"unknown permission: {permission}")

    def dependency(user: Annotated[User, Depends(get_current_user)]) -> User:
        if not has_permission(user.role, permission):
            raise ApiError(403, FORBIDDEN, "permission required")
        return user

    return dependency


def get_rate_limiter(request: Request) -> LoginRateLimiter:
    """Return the single ``ip|email`` login rate limiter stored on the app."""
    limiter: LoginRateLimiter | None = getattr(request.app.state, "login_rate_limiter", None)
    if limiter is None:
        limiter = LoginRateLimiter()
        request.app.state.login_rate_limiter = limiter
    return limiter


def get_ip_rate_limiter(request: Request) -> LoginRateLimiter:
    """Return the per-IP login rate limiter stored on the application."""
    limiter: LoginRateLimiter | None = getattr(request.app.state, "ip_rate_limiter", None)
    if limiter is None:
        limiter = LoginRateLimiter(max_attempts=20, window_seconds=900.0)
        request.app.state.ip_rate_limiter = limiter
    return limiter


def client_ip(request: Request) -> str:
    """Return the validated client IP (``X-Real-IP``, then socket peer)."""
    return get_client_ip(request)
