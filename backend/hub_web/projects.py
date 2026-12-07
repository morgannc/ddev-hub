"""Shared helpers for the project, dashboard and metrics endpoints.

Everything here is pure or database-only: the helpers never call the agent and
never touch Docker or ddev. Routes use them to merge the user metadata stored
in SQLite with the in-memory project state, to validate the metric time range
and to serialise audit rows and jobs without ever exposing a secret.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from .config import Settings
from .errors import NOT_FOUND, VALIDATION_ERROR, ApiError
from .jobs import job_to_dict
from .models import AuditEntry, Job, ProjectMeta
from .state import LiveState

DEFAULT_RANGE = "15m"
RETENTION_SECONDS = 900.0

_RANGE_SECONDS: dict[str, float] = {
    "1m": 60.0,
    "5m": 300.0,
    "15m": 900.0,
    "1h": 3600.0,
    "6h": 21600.0,
    "24h": 86400.0,
}

Project = dict[str, object]


def load_meta(db: DbSession) -> dict[str, ProjectMeta]:
    """Return every ``project_meta`` row keyed by project name."""
    rows = db.scalars(select(ProjectMeta)).all()
    return {row.project: row for row in rows}


def load_last_actions(db: DbSession) -> dict[str, datetime]:
    """Return the most recent audit or job timestamp per project.

    Two aggregate queries run regardless of the project count, so listing
    hundreds of projects stays bounded. A project with no audit entry or job is
    simply absent from the result.
    """
    latest: dict[str, datetime] = {}
    for target, at in db.execute(
        select(AuditEntry.target, func.max(AuditEntry.at)).group_by(AuditEntry.target)
    ).all():
        if isinstance(target, str) and isinstance(at, datetime):
            latest[target] = _as_utc(at)
    for name, at in db.execute(
        select(Job.project, func.max(Job.created_at)).group_by(Job.project)
    ).all():
        if not isinstance(name, str) or not isinstance(at, datetime):
            continue
        candidate = _as_utc(at)
        current = latest.get(name)
        if current is None or candidate > current:
            latest[name] = candidate
    return latest


def merge_meta(projects: list[Project], metas: Mapping[str, ProjectMeta]) -> list[Project]:
    """Add ``tags`` and ``owner`` to every project.

    A project without a metadata row gets the neutral defaults ``[]`` and
    ``""`` so the API shape is stable for the frontend.
    """
    merged: list[Project] = []
    for project in projects:
        item = dict(project)
        name = item.get("name")
        meta = metas.get(name) if isinstance(name, str) else None
        item["tags"] = list(meta.tags) if meta is not None else []
        item["owner"] = meta.owner if meta is not None else ""
        merged.append(item)
    return merged


def _iso(value: datetime) -> str:
    """Return a UTC naive or aware timestamp as an ISO 8601 string."""
    return _as_utc(value).isoformat()


def last_activity(
    project: Project,
    last_action: datetime | None,
) -> str | None:
    """Return the most recent activity timestamp for one project.

    ``last_commit_at`` comes from the agent (last commit reachable from
    ``HEAD``); ``last_action`` is the most recent hub audit or job for the
    project. The later of the two wins, and ``None`` means no known activity.
    """
    candidates: list[str] = []
    commit = project.get("last_commit_at")
    if isinstance(commit, str) and commit:
        candidates.append(commit)
    if last_action is not None:
        candidates.append(_iso(last_action))
    if not candidates:
        return None

    def _key(value: str) -> datetime:
        try:
            return _as_utc(datetime.fromisoformat(value))
        except ValueError:
            return datetime.min.replace(tzinfo=UTC)

    return max(candidates, key=_key)


def parse_range(value: str) -> float:
    """Return the window length in seconds, capped at the 15-minute retention.

    ``1m``, ``5m``, ``15m``, ``1h``, ``6h`` and ``24h`` are accepted. A longer
    window is truncated to :data:`RETENTION_SECONDS`, and any unknown value is
    rejected with ``web.validation_error`` (422).
    """
    normalized = value.strip().lower() if isinstance(value, str) else ""
    seconds = _RANGE_SECONDS.get(normalized)
    if seconds is None:
        raise ApiError(
            422,
            VALIDATION_ERROR,
            "invalid range",
            {"field": "range", "value": value},
        )
    return min(seconds, RETENTION_SECONDS)


def project_or_404(state: LiveState, name: str) -> Project:
    """Return one visible project, or raise ``web.not_found`` (404).

    ``LiveState`` already hides the ``self`` project and the excluded ones, so
    an unknown name and a hidden name are indistinguishable.
    """
    project = state.get_project(name)
    if project is None:
        raise ApiError(404, NOT_FOUND, "project not found", {"project": name})
    return project


def _as_utc(value: datetime) -> datetime:
    """Attach UTC to a naive timestamp read back from SQLite."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def serialize_audit(entry: AuditEntry, user_email: str | None) -> dict[str, object]:
    """Serialise one audit row with its resolved email and no secret."""
    return {
        "id": entry.id,
        "at": _as_utc(entry.at).isoformat(),
        "user_id": entry.user_id,
        "user_email": user_email,
        "ip": entry.ip,
        "action": entry.action,
        "target": entry.target,
        "result": entry.result,
        "details": dict(entry.details or {}),
    }


def serialize_job(job: Job, settings: Settings) -> dict[str, object]:
    """Serialise one job through the path-safe payload from :mod:`hub_web.jobs`."""
    return job_to_dict(job, data_dir=settings.data_dir)
