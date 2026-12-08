"""Project read, metadata, activity and log-proxy endpoints.

List, detail, metrics and activity reads are served from :class:`LiveState`
and SQLite only: no call reaches the agent, so the p95 target for reads holds
even when the agent is down. Only the log stream is proxied, read-only, from
the agent NDJSON endpoint and re-emitted as Server-Sent Events.

Every route requires ``get_current_user`` through a permission dependency:
``projects.view`` for reads (Viewer included), ``projects.logs`` for the log
stream (Viewer included) and ``projects.meta`` for the metadata update (Admin
only), which also uses the CSRF double-submit.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncGenerator
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession
from sse_starlette.sse import EventSourceResponse

from ..agent_client import AgentClient, AgentUnavailable
from ..audit import record_audit
from ..auth import require_csrf
from ..config import Settings, get_settings
from ..db import get_db
from ..dependencies import require_permission
from ..errors import AGENT_UNAVAILABLE, NOT_READY, VALIDATION_ERROR, ApiError
from ..middleware import get_client_ip
from ..models import AuditEntry, Job, ProjectMeta, User
from ..projects import (
    DEFAULT_RANGE,
    last_activity,
    load_last_actions,
    load_meta,
    merge_meta,
    parse_range,
    project_or_404,
    serialize_audit,
    serialize_job,
)
from ..state import LiveState
from .stream import session_validator, with_session_revalidation

router = APIRouter(prefix="/api", tags=["projects"])

_PING_SECONDS = 15
_SERVICE_RE = re.compile(r"^[a-z0-9_-]+$")
_SORT_FIELDS = frozenset({"name", "status", "cpu", "memory", "disk"})
_AUDIT_LIMIT = 50
_JOBS_LIMIT = 20
_MAX_TAGS = 20
_MAX_TAG_LENGTH = 32
_MAX_OWNER_LENGTH = 120

Viewer = Annotated[User, Depends(require_permission("projects.view"))]
LogReader = Annotated[User, Depends(require_permission("projects.logs"))]
MetaAdmin = Annotated[User, Depends(require_permission("projects.meta"))]
Csrf = Annotated[None, Depends(require_csrf)]
Db = Annotated[DbSession, Depends(get_db)]


class MetaRequest(BaseModel):
    """Payload accepted by ``PUT /api/projects/{name}/meta``."""

    model_config = {"extra": "forbid"}

    tags: list[str] = []
    owner: str = ""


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


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _number(value: object) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return 0.0


def _name(project: dict[str, object]) -> str:
    name = project.get("name")
    return name if isinstance(name, str) else ""


def _parse_sort(value: str) -> tuple[str, bool]:
    """Return ``(field, descending)`` or raise a 422 for an unknown value."""
    field = value
    descending = False
    if field.startswith("-"):
        descending = True
        field = field[1:]
    if field not in _SORT_FIELDS:
        raise ApiError(
            422,
            VALIDATION_ERROR,
            "invalid sort",
            {"field": "sort", "value": value},
        )
    return field, descending


def _sort_key(project: dict[str, object], field: str) -> float | str:
    if field == "name":
        return _text(project.get("name")).casefold()
    if field == "status":
        return _text(project.get("status"))
    if field == "cpu":
        return _number(project.get("cpu_percent"))
    if field == "memory":
        return _number(project.get("memory_mb"))
    return _number(project.get("disk_bytes"))


def _matches(
    project: dict[str, object],
    *,
    status: str | None,
    project_type: str | None,
    php: str | None,
    tag: str | None,
    owner: str | None,
    query: str | None,
) -> bool:
    if status and _text(project.get("status")) != status:
        return False
    if project_type and _text(project.get("type")) != project_type:
        return False
    if php and _text(project.get("php_version")) != php:
        return False
    raw_tags = project.get("tags")
    if tag:
        if not isinstance(raw_tags, list):
            return False
        if tag not in [str(item) for item in raw_tags]:
            return False
    if owner is not None and _text(project.get("owner")) != owner:
        return False
    if query is not None and query.strip():
        needle = query.strip().casefold()
        haystacks = (
            _text(project.get("name")),
            _text(project.get("approot")),
            _text(project.get("cms")),
            _text(project.get("branch")),
        )
        if not any(needle in value.casefold() for value in haystacks):
            return False
    return True


def _validate_meta(payload: MetaRequest) -> tuple[list[str], str]:
    """Validate and normalise the tags and owner, else raise a 422."""
    if len(payload.tags) > _MAX_TAGS:
        raise ApiError(
            422,
            VALIDATION_ERROR,
            "too many tags",
            {"field": "tags", "max_length": _MAX_TAGS},
        )
    tags: list[str] = []
    seen: set[str] = set()
    for raw in payload.tags:
        value = raw.strip()
        if not 1 <= len(value) <= _MAX_TAG_LENGTH:
            raise ApiError(
                422,
                VALIDATION_ERROR,
                "invalid tag length",
                {"field": "tags", "max_length": _MAX_TAG_LENGTH},
            )
        if "<" in value or ">" in value:
            raise ApiError(
                422,
                VALIDATION_ERROR,
                "tag must not contain HTML",
                {"field": "tags"},
            )
        if value in seen:
            raise ApiError(
                422,
                VALIDATION_ERROR,
                "duplicate tag",
                {"field": "tags"},
            )
        seen.add(value)
        tags.append(value)

    owner = payload.owner.strip()
    if len(owner) > _MAX_OWNER_LENGTH:
        raise ApiError(
            422,
            VALIDATION_ERROR,
            "owner too long",
            {"field": "owner", "max_length": _MAX_OWNER_LENGTH},
        )
    return tags, owner


@router.get("/projects", response_model=None)
def list_projects(
    _viewer: Viewer,
    db: Db,
    request: Request,
    status: str | None = None,
    type: str | None = None,
    php: str | None = None,
    tag: str | None = None,
    owner: str | None = None,
    q: str | None = None,
    sort: str = "name",
) -> dict[str, object]:
    """List visible projects with merged metadata, filters and sorting."""
    field, descending = _parse_sort(sort)
    metas = load_meta(db)
    actions = load_last_actions(db)
    merged = [
        {**project, "last_activity": last_activity(project, actions.get(_name(project)))}
        for project in merge_meta(_live_state(request).projects(), metas)
    ]
    selected = [
        project
        for project in merged
        if _matches(
            project,
            status=status,
            project_type=type,
            php=php,
            tag=tag,
            owner=owner,
            query=q,
        )
    ]
    selected.sort(key=lambda project: _sort_key(project, field), reverse=descending)
    return {"projects": selected}


@router.get("/projects/{name}", response_model=None)
def get_project(name: str, _viewer: Viewer, db: Db, request: Request) -> dict[str, object]:
    """Return one visible project with its merged metadata, or 404."""
    project = project_or_404(_live_state(request), name)
    merged = merge_meta([project], load_meta(db))[0]
    merged["last_activity"] = last_activity(project, load_last_actions(db).get(name))
    return merged


@router.get("/projects/{name}/metrics", response_model=None)
def get_project_metrics(
    name: str,
    _viewer: Viewer,
    request: Request,
    range_: Annotated[str, Query(alias="range")] = DEFAULT_RANGE,
) -> dict[str, object]:
    """Return one project's retained metric samples for the requested window."""
    state = _live_state(request)
    project_or_404(state, name)
    seconds = parse_range(range_)
    return {
        "range": range_,
        "seconds": int(seconds),
        "points": state.project_metrics(name, seconds),
    }


@router.get("/projects/{name}/activity", response_model=None)
def get_project_activity(
    name: str,
    _viewer: Viewer,
    db: Db,
    request: Request,
) -> dict[str, object]:
    """Return the last audit rows and jobs for one visible project."""
    project_or_404(_live_state(request), name)

    audit_rows = db.execute(
        select(AuditEntry, User.email)
        .outerjoin(User, AuditEntry.user_id == User.id)
        .where(AuditEntry.target == name)
        .order_by(AuditEntry.at.desc(), AuditEntry.id.desc())
        .limit(_AUDIT_LIMIT)
    ).all()
    jobs = db.scalars(
        select(Job)
        .where(Job.project == name)
        .order_by(Job.created_at.desc(), Job.id.desc())
        .limit(_JOBS_LIMIT)
    ).all()
    settings = _settings(request)
    return {
        "audit": [serialize_audit(entry, email) for entry, email in audit_rows],
        "jobs": [serialize_job(job, settings) for job in jobs],
    }


@router.put("/projects/{name}/meta", response_model=None)
def update_project_meta(
    name: str,
    payload: MetaRequest,
    admin: MetaAdmin,
    _csrf: Csrf,
    db: Db,
    request: Request,
) -> dict[str, object]:
    """Replace the tags and owner of one visible project (Admin + CSRF)."""
    project_or_404(_live_state(request), name)
    tags, owner = _validate_meta(payload)

    meta = db.get(ProjectMeta, name)
    if meta is None:
        meta = ProjectMeta(project=name, tags=tags, owner=owner)
        db.add(meta)
    else:
        meta.tags = tags
        meta.owner = owner
        meta.updated_at = datetime.now(UTC)

    record_audit(
        db,
        user_id=admin.id,
        ip=get_client_ip(request),
        action="project.meta",
        target=name,
        result="success",
        details={"tags": tags, "owner": owner},
    )
    return {"tags": tags, "owner": owner}


async def project_log_frames(
    client: AgentClient,
    name: str,
    service: str,
    tail: int,
) -> AsyncGenerator[dict[str, str], None]:
    """Proxy the agent's NDJSON log stream as SSE frames.

    ``line`` events become ``log`` frames, ``exit`` becomes a final ``end``
    frame carrying only the exit code, and an ``AgentUnavailable`` raised mid
    stream becomes an ``error`` frame with the stable code. The agent stream is
    always closed, including when the browser disconnects.
    """
    stream = cast(
        "AsyncGenerator[dict[str, object], None]",
        client.stream_logs(name, service, tail),
    )
    async with aclosing(stream):
        try:
            async for event in stream:
                event_type = event.get("type")
                if event_type == "line":
                    yield {"event": "log", "data": _text(event.get("line"))}
                elif event_type == "exit":
                    yield {
                        "event": "end",
                        "data": json.dumps(
                            {"code": event.get("code")},
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                    }
                    return
        except AgentUnavailable:
            yield {
                "event": "error",
                "data": json.dumps(
                    {"code": AGENT_UNAVAILABLE},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            }


@router.get("/projects/{name}/logs", response_model=None)
async def get_project_logs(
    name: str,
    _reader: LogReader,
    db: Db,
    request: Request,
    service: Annotated[str, Query(pattern=_SERVICE_RE.pattern)] = "web",
    tail: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> EventSourceResponse:
    """Stream one project service's logs as SSE, proxied read-only from the agent."""
    project_or_404(_live_state(request), name)
    client = _agent_client(request)
    try:
        healthy = await client.health()
    except Exception:
        healthy = False
    if not healthy:
        raise ApiError(
            502,
            AGENT_UNAVAILABLE,
            "agent unavailable",
            retryable=True,
        )
    return EventSourceResponse(
        with_session_revalidation(
            project_log_frames(client, name, service, tail),
            is_valid=session_validator(request, db, _settings(request)),
        ),
        ping=_PING_SECONDS,
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
