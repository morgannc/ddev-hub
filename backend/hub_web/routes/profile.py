"""Profile endpoints for the signed-in user (SPECS §7.4, §7.5).

Every authenticated user, Admin or Viewer, may read and edit their own name
and language and change their own password. Mutations require the CSRF
double-submit. The profile response never contains ``password_hash``.

A password change verifies the current password, applies the 12-character
minimum, hashes with argon2id and revokes every *other* session while keeping
the current browser signed in. ``/api/profile/password`` is the endpoint the
frontend calls after login when ``must_change_password`` is true.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session as DbSession

from ..audit import record_audit
from ..auth import (
    hash_password,
    require_csrf,
    revoke_other_sessions,
    validate_password,
    verify_password,
)
from ..db import get_db
from ..dependencies import get_current_user
from ..errors import VALIDATION_ERROR, ApiError
from ..middleware import get_client_ip
from ..models import Session as LoginSession
from ..models import User
from .auth import UserPublic, permissions_for, serialize_user

router = APIRouter(prefix="/api", tags=["profile"])


class ProfileResponse(BaseModel):
    """The signed-in user's public record plus their granted permissions."""

    user: UserPublic
    permissions: list[str]


class ProfileUpdate(BaseModel):
    """Payload accepted by ``PUT /api/profile``; email and role are immutable."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=120)
    language: Literal["en", "fr"]

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        stripped = value.strip()
        if not 1 <= len(stripped) <= 120:
            raise ValueError("name must be between 1 and 120 characters")
        return stripped


class PasswordChange(BaseModel):
    """Payload accepted by ``POST /api/profile/password``."""

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(max_length=1024)


class StatusResponse(BaseModel):
    """A generic success acknowledgement."""

    status: str


CurrentUser = Annotated[User, Depends(get_current_user)]
Csrf = Annotated[None, Depends(require_csrf)]
Db = Annotated[DbSession, Depends(get_db)]


def _profile(user: User) -> ProfileResponse:
    return ProfileResponse(
        user=serialize_user(user),
        permissions=permissions_for(user.role),
    )


@router.get("/profile", response_model=ProfileResponse)
def get_profile(user: CurrentUser) -> ProfileResponse:
    """Return the public profile and permissions of the current user."""
    return _profile(user)


@router.put("/profile", response_model=ProfileResponse)
def update_profile(
    payload: ProfileUpdate,
    user: CurrentUser,
    _csrf: Csrf,
    request: Request,
    db: Db,
) -> ProfileResponse:
    """Update the current user's name and language, then audit it."""
    user.name = payload.name
    user.language = payload.language
    db.commit()
    db.refresh(user)

    record_audit(
        db,
        user_id=user.id,
        ip=get_client_ip(request),
        action="profile.update",
        target=user.email,
        result="success",
        details={"fields": sorted(payload.model_dump())},
    )
    return _profile(user)


@router.post("/profile/password", response_model=StatusResponse)
def change_password(
    payload: PasswordChange,
    user: CurrentUser,
    _csrf: Csrf,
    request: Request,
    db: Db,
) -> StatusResponse:
    """Change the current password and revoke every other session.

    A wrong current password is a 422 ``web.validation_error`` on
    ``current_password`` rather than a 401: the session itself stays valid.
    """
    if not verify_password(user.password_hash, payload.current_password):
        raise ApiError(
            422,
            VALIDATION_ERROR,
            "current password is incorrect",
            {"field": "current_password"},
        )
    if payload.new_password == payload.current_password:
        raise ApiError(
            422,
            VALIDATION_ERROR,
            "new password must differ from current password",
            {"field": "new_password"},
        )
    validate_password(payload.new_password)

    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = False
    db.commit()
    db.refresh(user)

    login_session: LoginSession | None = getattr(request.state, "session", None)
    keep_token_hash = login_session.token_hash if login_session is not None else ""
    revoke_other_sessions(db, user.id, keep_token_hash)

    record_audit(
        db,
        user_id=user.id,
        ip=get_client_ip(request),
        action="profile.password",
        target=user.email,
        result="success",
        details={},
    )
    return StatusResponse(status="ok")
