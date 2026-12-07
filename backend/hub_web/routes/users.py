"""User-management and role-matrix endpoints (SPECS §7.4, §7.5).

Every route requires the ``users.manage`` permission (Admin only) and the
mutating routes additionally enforce the CSRF double-submit headers. The
module never serialises ``password_hash``: a temporary password is returned
exactly once, at creation or reset, and never stored or logged in clear text.

Anti-lockout guards keep at least one usable administrator: the last active
admin cannot be demoted, deactivated or deleted, and an admin cannot demote,
deactivate or delete itself.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession

from ..audit import record_audit
from ..auth import (
    PERMISSIONS,
    generate_secret,
    hash_password,
    require_csrf,
    revoke_user_sessions,
    role_permissions,
)
from ..db import get_db
from ..dependencies import require_permission
from ..errors import CONFLICT, NOT_FOUND, ApiError
from ..middleware import get_client_ip
from ..models import User

# 18 random bytes encode to 24 URL-safe characters, above the 12 minimum.
TEMP_PASSWORD_BYTES = 18

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

router = APIRouter(prefix="/api", tags=["users"])


class UserOut(BaseModel):
    """The public view of a user; never includes ``password_hash``."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    name: str
    role: str
    language: str
    active: bool
    must_change_password: bool
    created_at: datetime
    last_login_at: datetime | None


class UserCreate(BaseModel):
    """Payload accepted by ``POST /api/users``."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(max_length=254)
    name: str = Field(min_length=1, max_length=120)
    role: Literal["admin", "viewer"] = "viewer"
    language: Literal["en", "fr"] = "en"

    @field_validator("email")
    @classmethod
    def _clean_email(cls, value: str) -> str:
        normalised = value.strip().lower()
        if len(normalised) > 254 or _EMAIL_RE.match(normalised) is None:
            raise ValueError("invalid email address")
        return normalised

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        stripped = value.strip()
        if not 1 <= len(stripped) <= 120:
            raise ValueError("name must be between 1 and 120 characters")
        return stripped


class UserUpdate(BaseModel):
    """Payload accepted by ``PUT /api/users/{id}``; email is immutable."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=120)
    role: Literal["admin", "viewer"] | None = None
    language: Literal["en", "fr"] | None = None
    active: bool | None = None

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not 1 <= len(stripped) <= 120:
            raise ValueError("name must be between 1 and 120 characters")
        return stripped


class UserCreated(UserOut):
    """A user just created or reset; the temporary password is shown once."""

    temporary_password: str


class PermissionRow(BaseModel):
    """One row of the read-only role matrix."""

    key: str
    admin: bool
    viewer: bool


class RolesResponse(BaseModel):
    """The fixed role matrix in the stable SPECS §7.4 order."""

    permissions: list[PermissionRow]


def _serialize(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        name=user.name,
        role=user.role,
        language=user.language,
        active=user.active,
        must_change_password=user.must_change_password,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )


def _created(user: User, temporary_password: str) -> UserCreated:
    return UserCreated(
        **_serialize(user).model_dump(),
        temporary_password=temporary_password,
    )


def _require_user(db: DbSession, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise ApiError(404, NOT_FOUND, "user not found")
    return user


def _active_admin_count(db: DbSession) -> int:
    total = db.scalar(
        select(func.count()).select_from(User).where(User.role == "admin", User.active.is_(True))
    )
    return total or 0


AdminUser = Annotated[User, Depends(require_permission("users.manage"))]
Csrf = Annotated[None, Depends(require_csrf)]
Db = Annotated[DbSession, Depends(get_db)]


@router.get("/users", response_model=list[UserOut])
def list_users(_admin: AdminUser, db: Db) -> list[UserOut]:
    """List every user sorted by email, without password hashes."""
    users = db.scalars(select(User).order_by(func.lower(User.email), User.email)).all()
    return [_serialize(user) for user in users]


@router.post("/users", response_model=UserCreated, status_code=201)
def create_user(
    payload: UserCreate,
    admin: AdminUser,
    _csrf: Csrf,
    request: Request,
    db: Db,
) -> UserCreated:
    """Create a user with a one-time temporary password and audit it."""
    if db.scalar(select(User).where(func.lower(User.email) == payload.email)) is not None:
        raise ApiError(409, CONFLICT, "user already exists")

    temporary_password = generate_secret(TEMP_PASSWORD_BYTES)
    user = User(
        email=payload.email,
        name=payload.name,
        password_hash=hash_password(temporary_password),
        role=payload.role,
        language=payload.language,
        active=True,
        must_change_password=True,
        last_login_at=None,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(409, CONFLICT, "user already exists") from exc
    db.refresh(user)

    record_audit(
        db,
        user_id=admin.id,
        ip=get_client_ip(request),
        action="user.create",
        target=user.email,
        result="success",
        details={"role": user.role},
    )
    return _created(user, temporary_password)


@router.put("/users/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    payload: UserUpdate,
    admin: AdminUser,
    _csrf: Csrf,
    request: Request,
    db: Db,
) -> UserOut:
    """Update ``name``/``role``/``language``/``active`` with lockout guards."""
    user = _require_user(db, user_id)

    new_role = payload.role if payload.role is not None else user.role
    new_active = payload.active if payload.active is not None else user.active

    if user.id == admin.id and user.role == "admin" and new_role != "admin":
        raise ApiError(409, CONFLICT, "cannot demote yourself")
    if user.id == admin.id and user.active and not new_active:
        raise ApiError(409, CONFLICT, "cannot deactivate yourself")
    if (
        user.role == "admin"
        and user.active
        and (new_role != "admin" or not new_active)
        and _active_admin_count(db) <= 1
    ):
        raise ApiError(409, CONFLICT, "cannot remove the last administrator")

    role_changed = new_role != user.role
    deactivating = user.active and not new_active

    if payload.name is not None:
        user.name = payload.name
    if payload.language is not None:
        user.language = payload.language
    user.role = new_role
    user.active = new_active
    db.commit()
    db.refresh(user)

    if role_changed or deactivating:
        revoke_user_sessions(db, user.id)

    changed = sorted(payload.model_dump(exclude_none=True))
    record_audit(
        db,
        user_id=admin.id,
        ip=get_client_ip(request),
        action="user.update",
        target=user.email,
        result="success",
        details={"fields": changed},
    )
    return _serialize(user)


@router.delete("/users/{user_id}", status_code=204)
def delete_user(
    user_id: int,
    admin: AdminUser,
    _csrf: Csrf,
    request: Request,
    db: Db,
) -> Response:
    """Delete a user after revoking sessions, keeping the last admin."""
    user = _require_user(db, user_id)

    if user.id == admin.id:
        raise ApiError(409, CONFLICT, "cannot delete yourself")
    if user.role == "admin" and user.active and _active_admin_count(db) <= 1:
        raise ApiError(409, CONFLICT, "cannot delete the last administrator")

    target = user.email
    revoke_user_sessions(db, user.id)
    db.delete(user)
    db.commit()

    record_audit(
        db,
        user_id=admin.id,
        ip=get_client_ip(request),
        action="user.delete",
        target=target,
        result="success",
    )
    return Response(status_code=204)


@router.post("/users/{user_id}/reset-password", response_model=UserCreated)
def reset_password(
    user_id: int,
    admin: AdminUser,
    _csrf: Csrf,
    request: Request,
    db: Db,
) -> UserCreated:
    """Issue a new one-time temporary password and revoke every session."""
    user = _require_user(db, user_id)

    temporary_password = generate_secret(TEMP_PASSWORD_BYTES)
    user.password_hash = hash_password(temporary_password)
    user.must_change_password = True
    db.commit()
    db.refresh(user)
    revoke_user_sessions(db, user.id)

    record_audit(
        db,
        user_id=admin.id,
        ip=get_client_ip(request),
        action="user.reset_password",
        target=user.email,
        result="success",
    )
    return _created(user, temporary_password)


@router.post("/users/{user_id}/revoke-sessions", status_code=204)
def revoke_sessions(
    user_id: int,
    admin: AdminUser,
    _csrf: Csrf,
    request: Request,
    db: Db,
) -> Response:
    """Revoke every active session of a user."""
    user = _require_user(db, user_id)
    revoke_user_sessions(db, user.id)

    record_audit(
        db,
        user_id=admin.id,
        ip=get_client_ip(request),
        action="user.revoke_sessions",
        target=user.email,
        result="success",
    )
    return Response(status_code=204)


@router.get("/roles", response_model=RolesResponse)
def list_roles(_admin: AdminUser) -> RolesResponse:
    """Return the read-only role matrix in the stable SPECS §7.4 order."""
    rows = [
        PermissionRow(
            key=key,
            admin=key in role_permissions("admin"),
            viewer=key in role_permissions("viewer"),
        )
        for key in PERMISSIONS
    ]
    return RolesResponse(permissions=rows)
