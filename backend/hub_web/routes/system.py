"""System information and the admin-only OpenAPI document (SPECS §7.5).

``GET /api/system/info`` is available to every authenticated user. It always
answers 200: when the agent is unreachable the version fields are ``null`` and
``agent`` is ``"down"``, so the Settings screen can render without an error.

``GET /api/openapi.json`` is Admin-only. FastAPI's public ``/docs``,
``/redoc`` and ``/openapi.json`` stay disabled; the schema is only served
through this permission-checked route.
"""

from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import __version__
from ..agent_client import AgentClient, AgentError, AgentProtocolError, AgentUnavailable
from ..config import Settings, get_settings
from ..dependencies import get_current_user, require_admin
from ..models import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["system"])


class SystemInfo(BaseModel):
    """Hub, agent and host information shown read-only in Settings."""

    hub_version: str
    agent: Literal["ok", "down"]
    ip_filter_enabled: bool
    public_url: str
    exposure_warning: bool
    ddev_version: str | None = None
    docker_version: str | None = None
    os: str | None = None
    hostname: str | None = None
    cpu_count: int | None = None
    memory_total_bytes: int | None = None
    memory_available_bytes: int | None = None
    load_average: list[float] | None = None


CurrentUser = Annotated[User, Depends(get_current_user)]
Admin = Annotated[User, Depends(require_admin)]


def _settings(request: Request) -> Settings:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    return settings if settings is not None else get_settings()


def _agent_client(request: Request) -> AgentClient | None:
    client: AgentClient | None = getattr(request.app.state, "agent_client", None)
    return client


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _integer(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _load_average(value: object) -> list[float] | None:
    if not isinstance(value, list):
        return None
    result: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        result.append(float(item))
    return result


@router.get("/system/info", response_model=SystemInfo)
async def system_info(
    _user: CurrentUser,
    request: Request,
) -> SystemInfo:
    """Return hub settings plus agent/host versions, or null versions if down."""
    settings = _settings(request)
    client = _agent_client(request)
    if client is None:
        return SystemInfo(
            hub_version=__version__,
            agent="down",
            ip_filter_enabled=settings.ip_filter_enabled,
            public_url=settings.public_url,
            exposure_warning=settings.exposure_warning,
        )

    try:
        info = await client.system()
    except (AgentUnavailable, AgentError, AgentProtocolError) as exc:
        logger.debug("agent system info unavailable: %s", exc)
        return SystemInfo(
            hub_version=__version__,
            agent="down",
            ip_filter_enabled=settings.ip_filter_enabled,
            public_url=settings.public_url,
            exposure_warning=settings.exposure_warning,
        )

    return SystemInfo(
        hub_version=__version__,
        agent="ok",
        ip_filter_enabled=settings.ip_filter_enabled,
        public_url=settings.public_url,
        exposure_warning=settings.exposure_warning,
        ddev_version=_text(info.get("ddev_version")),
        docker_version=_text(info.get("docker_version")),
        os=_text(info.get("os")),
        hostname=_text(info.get("hostname")),
        cpu_count=_integer(info.get("cpu_count")),
        memory_total_bytes=_integer(info.get("memory_total_bytes")),
        memory_available_bytes=_integer(info.get("memory_available_bytes")),
        load_average=_load_average(info.get("load_average")),
    )


@router.get("/openapi.json", response_model=None)
def openapi_document(_admin: Admin, request: Request) -> JSONResponse:
    """Return the generated OpenAPI schema to administrators only."""
    return JSONResponse(request.app.openapi())
