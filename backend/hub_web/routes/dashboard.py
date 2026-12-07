"""Dashboard and host-metric endpoints (SPECS §7.5, §8).

Both routes require ``projects.view`` (Viewer included) and answer from the
in-memory :class:`LiveState` plus a few read-only SQLite queries. They never
call the agent, so the dashboard stays consistent and fast even when the agent
is down. Alert payloads carry stable codes and parameters only: the frontend
owns every translated string.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from ..config import Settings, get_settings
from ..db import get_db
from ..dependencies import require_permission
from ..errors import NOT_READY, ApiError
from ..models import AuditEntry, Job, User
from ..projects import (
    DEFAULT_RANGE,
    RETENTION_SECONDS,
    parse_range,
    serialize_audit,
    serialize_job,
)
from ..state import LiveState

router = APIRouter(prefix="/api", tags=["dashboard"])

Viewer = Annotated[User, Depends(require_permission("projects.view"))]
Db = Annotated[DbSession, Depends(get_db)]

_ACTIVITY_LIMIT = 10
_RUNNING_JOBS_LIMIT = 20
_DISK_THRESHOLD = 85.0


def _live_state(request: Request) -> LiveState:
    state: LiveState | None = getattr(request.app.state, "live_state", None)
    if state is None:
        raise ApiError(503, NOT_READY, "live state not ready")
    return state


def _settings(request: Request) -> Settings:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    return settings if settings is not None else get_settings()


def _status(project: dict[str, object]) -> str:
    value = project.get("status")
    return value if isinstance(value, str) else ""


def _count(db: DbSession, status: str) -> int:
    return int(db.scalar(select(func.count()).select_from(Job).where(Job.status == status)) or 0)


def _disk_alerts(host: dict[str, object] | None) -> list[dict[str, object]]:
    """Build one ``host.disk_high`` alert per disk above the threshold."""
    alerts: list[dict[str, object]] = []
    if host is None:
        return alerts
    disks = host.get("disks")
    if not isinstance(disks, list):
        return alerts
    for disk in disks:
        if not isinstance(disk, dict):
            continue
        percent = disk.get("percent")
        if isinstance(percent, bool) or not isinstance(percent, (int, float)):
            continue
        if percent > _DISK_THRESHOLD:
            alerts.append(
                {
                    "code": "host.disk_high",
                    "severity": "warning",
                    "params": {"mount": disk.get("mount", ""), "percent": percent},
                }
            )
    return alerts


@router.get("/metrics/host", response_model=None)
def host_metrics(
    _viewer: Viewer,
    request: Request,
    range_: Annotated[str, Query(alias="range")] = DEFAULT_RANGE,
) -> dict[str, object]:
    """Return the retained host metric samples for the requested window."""
    state = _live_state(request)
    seconds = parse_range(range_)
    return {
        "range": range_,
        "seconds": int(seconds),
        "points": state.host_metrics(seconds=seconds),
    }


@router.get("/dashboard", response_model=None)
def dashboard(viewer: Viewer, db: Db, request: Request) -> dict[str, object]:
    """Return KPIs, alerts, recent activity, running jobs and host metrics."""
    state = _live_state(request)
    projects = state.projects()

    kpis = {
        "total": len(projects),
        "running": sum(1 for project in projects if _status(project) == "running"),
        "stopped": sum(1 for project in projects if _status(project) == "stopped"),
        "degraded": sum(1 for project in projects if _status(project) == "degraded"),
        "missing": sum(1 for project in projects if _status(project) == "missing"),
        "jobs_running": _count(db, "running"),
        "jobs_queued": _count(db, "queued"),
    }

    samples = state.host_metrics(seconds=RETENTION_SECONDS)
    host = samples[-1] if samples else None

    alerts: list[dict[str, object]] = []
    if not state.agent_connected:
        alerts.append({"code": "agent.down", "severity": "error", "params": {}})
    for project in projects:
        name = project.get("name")
        if not isinstance(name, str):
            continue
        status = _status(project)
        if status == "degraded":
            alerts.append(
                {
                    "code": "project.degraded",
                    "severity": "warning",
                    "params": {"project": name},
                }
            )
        elif status == "missing":
            alerts.append(
                {
                    "code": "project.missing",
                    "severity": "warning",
                    "params": {"project": name},
                }
            )
    settings = _settings(request)
    if viewer.role == "admin" and not settings.ip_filter_enabled:
        alerts.append({"code": "security.ip_filter_disabled", "severity": "warning", "params": {}})
    alerts.extend(_disk_alerts(host))

    audit_rows = db.execute(
        select(AuditEntry, User.email)
        .outerjoin(User, AuditEntry.user_id == User.id)
        .order_by(AuditEntry.at.desc(), AuditEntry.id.desc())
        .limit(_ACTIVITY_LIMIT)
    ).all()

    jobs = db.scalars(
        select(Job)
        .where(Job.status.in_(("queued", "running")))
        .order_by(Job.created_at.desc(), Job.id.desc())
        .limit(_RUNNING_JOBS_LIMIT)
    ).all()

    return {
        "kpis": kpis,
        "alerts": alerts,
        "recent_activity": [serialize_audit(entry, email) for entry, email in audit_rows],
        "running_jobs": [serialize_job(job, settings) for job in jobs],
        "host": host,
        "agent_connected": bool(state.agent_connected),
    }
