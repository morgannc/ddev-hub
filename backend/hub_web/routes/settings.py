"""Functional settings and discovery-rescan endpoints (SPECS §7.5).

Both routes are Admin-only (``settings.manage``) and mutating calls use the
CSRF double-submit. The excluded-project list is the only functional setting:
it is persisted in SQLite through :mod:`hub_web.settings_store` and pushed to
the live state immediately so future reads and SSE frames are filtered.

Rescan only asks the agent to refresh its registry; the web API never performs
a project action (start/stop/restart) here.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session as DbSession

from ..agent_client import AgentClient, AgentError, AgentProtocolError, AgentUnavailable
from ..audit import record_audit
from ..auth import require_csrf
from ..config import Settings, get_settings
from ..db import get_db
from ..dependencies import require_permission
from ..errors import (
    AGENT_UNAVAILABLE,
    NOT_READY,
    VALIDATION_ERROR,
    ApiError,
)
from ..middleware import get_client_ip
from ..models import User
from ..settings_store import load_excluded_projects, save_excluded_projects
from ..state import LiveState

router = APIRouter(prefix="/api", tags=["settings"])

MAX_EXCLUDED_PROJECTS = 100


class SettingsResponse(BaseModel):
    """The functional settings exposed to the browser."""

    excluded_projects: list[str]


class SettingsUpdate(BaseModel):
    """Payload accepted by ``PUT /api/settings``."""

    model_config = ConfigDict(extra="forbid")

    excluded_projects: list[str] = Field(max_length=MAX_EXCLUDED_PROJECTS)


class StatusResponse(BaseModel):
    """A generic success acknowledgement."""

    status: str


Admin = Annotated[User, Depends(require_permission("settings.manage"))]
Csrf = Annotated[None, Depends(require_csrf)]
Db = Annotated[DbSession, Depends(get_db)]


def _settings(request: Request) -> Settings:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    return settings if settings is not None else get_settings()


def _live_state(request: Request) -> LiveState:
    state: LiveState | None = getattr(request.app.state, "live_state", None)
    if state is None:
        raise ApiError(503, NOT_READY, "live state not ready")
    return state


def _agent_client(request: Request) -> AgentClient:
    client: AgentClient | None = getattr(request.app.state, "agent_client", None)
    if client is None:
        raise ApiError(503, NOT_READY, "agent client not ready")
    return client


@router.get("/settings", response_model=SettingsResponse)
def get_settings_route(_admin: Admin, request: Request) -> SettingsResponse:
    """Return the persisted excluded-project list, sorted."""
    names = load_excluded_projects(_settings(request))
    return SettingsResponse(excluded_projects=sorted(names))


@router.put("/settings", response_model=SettingsResponse)
def update_settings(
    payload: SettingsUpdate,
    admin: Admin,
    _csrf: Csrf,
    request: Request,
    db: Db,
) -> SettingsResponse:
    """Replace the excluded-project list, apply it live and audit it."""
    if len(set(payload.excluded_projects)) != len(payload.excluded_projects):
        raise ApiError(
            422,
            VALIDATION_ERROR,
            "duplicate excluded project",
            {"field": "excluded_projects"},
        )

    state = _live_state(request)
    names = save_excluded_projects(_settings(request), payload.excluded_projects)
    state.set_excluded_projects(names)

    record_audit(
        db,
        user_id=admin.id,
        ip=get_client_ip(request),
        action="settings.update",
        target="excluded_projects",
        result="success",
        details={"excluded_projects": sorted(names), "count": len(names)},
    )
    return SettingsResponse(excluded_projects=sorted(names))


@router.post("/discovery/rescan", response_model=StatusResponse)
async def rescan(
    admin: Admin,
    _csrf: Csrf,
    request: Request,
    db: Db,
) -> StatusResponse:
    """Ask the agent to refresh its registry; never starts or stops a project."""
    client = _agent_client(request)
    try:
        await client.rescan()
    except (AgentUnavailable, AgentError, AgentProtocolError) as exc:
        record_audit(
            db,
            user_id=admin.id,
            ip=get_client_ip(request),
            action="discovery.rescan",
            target="discovery",
            result="failure",
            details={"reason": "agent_unavailable"},
        )
        raise ApiError(
            502,
            AGENT_UNAVAILABLE,
            "agent unavailable",
            retryable=True,
        ) from exc

    record_audit(
        db,
        user_id=admin.id,
        ip=get_client_ip(request),
        action="discovery.rescan",
        target="discovery",
        result="success",
        details={},
    )
    return StatusResponse(status="ok")
