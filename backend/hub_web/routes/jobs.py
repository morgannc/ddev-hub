"""Job, action and job-log endpoints (SPECS §7.3, §7.5).

Every read requires ``jobs.view`` (Viewer included); creating an action or a
bulk action requires ``projects.control`` (Viewer included); cancelling a job
requires ``jobs.cancel`` (Admin only). Mutations use the CSRF double-submit.

Jobs are created by :class:`~hub_web.jobs.JobService`; this module never calls
the agent, Docker or ddev directly. A project is first resolved through the
in-memory ``LiveState`` so the hidden ``self`` project and excluded projects
are indistinguishable from an unknown name (404). Actions on a busy project
surface the service's 409; bulk actions collect it per project and keep going.

The log route replays the persisted file, then follows the live broker until
the job closes. The broker subscription is registered before the file is read,
so no line produced during the replay is lost.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DbSession
from sse_starlette.sse import EventSourceResponse

from ..audit import record_audit
from ..auth import require_csrf
from ..config import Settings, get_settings
from ..db import get_db
from ..dependencies import require_permission
from ..errors import NOT_FOUND, NOT_READY, VALIDATION_ERROR, ApiError
from ..jobs import JobService, ProjectBusy, job_to_dict
from ..middleware import get_client_ip
from ..models import Job, User
from ..state import LiveState
from ..validation import is_valid_project_name
from .stream import session_validator, with_session_revalidation

router = APIRouter(prefix="/api", tags=["jobs"])

JobStatus = Literal["queued", "running", "success", "failed", "cancelled"]
JobAction = Literal["start", "stop", "restart"]

FINISHED_STATUSES = frozenset({"success", "failed", "cancelled"})
BULK_MIN_PROJECTS = 1
BULK_MAX_PROJECTS = 50
_PING_SECONDS = 15


class ActionRequest(BaseModel):
    """Payload accepted by ``POST /api/projects/{name}/actions``."""

    model_config = {"extra": "forbid"}

    action: JobAction


class BulkRequest(BaseModel):
    """Payload accepted by ``POST /api/projects/bulk``."""

    model_config = {"extra": "forbid"}

    action: JobAction
    projects: list[str] = Field(
        min_length=BULK_MIN_PROJECTS,
        max_length=BULK_MAX_PROJECTS,
    )


class JobOut(BaseModel):
    """One job as exposed by the JSON API; ``log_path`` stays relative."""

    id: str
    type: str
    project: str
    status: str
    user_id: int | None
    created_at: str | None
    started_at: str | None
    finished_at: str | None
    exit_code: int | None
    log_path: str | None
    error: str | None


class JobsResponse(BaseModel):
    """The job listing envelope."""

    jobs: list[JobOut]


class BulkError(BaseModel):
    """One project that could not be enqueued, with its stable error code."""

    project: str
    code: str


class BulkResponse(BaseModel):
    """The bulk result: created jobs plus the per-project errors."""

    jobs: list[JobOut]
    errors: list[BulkError]


def _settings(request: Request) -> Settings:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    return settings if settings is not None else get_settings()


def _job_service(request: Request) -> JobService:
    service: JobService | None = getattr(request.app.state, "job_service", None)
    if service is None:
        raise ApiError(503, NOT_READY, "job service not ready")
    return service


def _live_state(request: Request) -> LiveState:
    state: LiveState | None = getattr(request.app.state, "live_state", None)
    if state is None:
        raise ApiError(503, NOT_READY, "live state not ready")
    return state


def _serialize(job: Job, settings: Settings) -> JobOut:
    """Serialise a job through the service's path-safe payload."""
    return JobOut.model_validate(job_to_dict(job, data_dir=settings.data_dir))


def _require_visible(state: LiveState, name: str) -> None:
    """Raise 404 for an unknown, excluded or hidden (self) project."""
    if state.get_project(name) is None:
        raise ApiError(404, NOT_FOUND, "project not found", {"project": name})


def _end_frame(job: Job) -> dict[str, str]:
    """Build the terminal SSE frame carrying the final status and exit code."""
    return {
        "event": "end",
        "data": json.dumps(
            {"status": job.status, "exit_code": job.exit_code},
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    }


async def job_log_frames(
    service: JobService,
    job_id: str,
) -> AsyncIterator[dict[str, str]]:
    """Replay and then stream one job's log, ending with its final status.

    The live subscription is created before reading the file. A job already
    finished replays its file and closes immediately; a live job forwards the
    broker lines and, once the broker closes, re-reads the job to emit ``end``.
    The subscription is always closed in ``finally``.
    """
    counter = 0
    subscription = service.subscribe_logs(job_id)
    async with aclosing(subscription):
        for line in service.read_log(job_id).splitlines():
            counter += 1
            yield {"event": "log", "data": line, "id": str(counter)}

        job = service.get_job(job_id)
        if job is None:
            return
        if job.status in FINISHED_STATUSES:
            yield _end_frame(job)
            return

        async for line in subscription:
            counter += 1
            yield {"event": "log", "data": line, "id": str(counter)}

        job = service.get_job(job_id)
        if job is not None:
            yield _end_frame(job)


def _log_response(
    service: JobService,
    job_id: str,
    *,
    is_valid: Callable[[], bool],
) -> EventSourceResponse:
    return EventSourceResponse(
        with_session_revalidation(job_log_frames(service, job_id), is_valid=is_valid),
        ping=_PING_SECONDS,
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


JobReader = Annotated[User, Depends(require_permission("jobs.view"))]
ProjectController = Annotated[User, Depends(require_permission("projects.control"))]
JobCanceller = Annotated[User, Depends(require_permission("jobs.cancel"))]
Csrf = Annotated[None, Depends(require_csrf)]
Db = Annotated[DbSession, Depends(get_db)]


@router.get("/jobs", response_model=JobsResponse)
def list_jobs(
    _reader: JobReader,
    request: Request,
    status: JobStatus | None = None,
    project: str | None = None,
) -> JobsResponse:
    """List jobs, newest first, optionally filtered by status and project."""
    service = _job_service(request)
    if project is not None and project != "" and not is_valid_project_name(project):
        raise ApiError(
            422,
            VALIDATION_ERROR,
            "invalid project name",
            {"field": "project"},
        )
    settings = _settings(request)
    jobs = service.list_jobs(status=status, project=project or None)
    return JobsResponse(jobs=[_serialize(job, settings) for job in jobs])


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str, _reader: JobReader, request: Request) -> JobOut:
    """Return one job, or 404 when the id is unknown."""
    job = _job_service(request).get_job(job_id)
    if job is None:
        raise ApiError(404, NOT_FOUND, "job not found", {"job_id": job_id})
    return _serialize(job, _settings(request))


@router.post("/projects/{name}/actions", response_model=JobOut, status_code=201)
async def create_action(
    name: str,
    payload: ActionRequest,
    controller: ProjectController,
    _csrf: Csrf,
    request: Request,
    db: Db,
) -> JobOut:
    """Enqueue one start/stop/restart job for a visible project."""
    state = _live_state(request)
    _require_visible(state, name)
    service = _job_service(request)
    job = await service.create_job(name, payload.action, controller.id)

    record_audit(
        db,
        user_id=controller.id,
        ip=get_client_ip(request),
        action="job.create",
        target=name,
        result="success",
        details={"action": payload.action, "job_id": job.id},
    )
    return _serialize(job, _settings(request))


@router.post("/projects/bulk", response_model=BulkResponse, status_code=202)
async def create_bulk(
    payload: BulkRequest,
    controller: ProjectController,
    _csrf: Csrf,
    request: Request,
    db: Db,
) -> BulkResponse:
    """Enqueue one job per visible project, reporting the failures per name.

    An unknown, excluded or self project and a project with a job already
    queued/running never abort the batch: the name is added to ``errors`` and
    the remaining projects are still processed.
    """
    state = _live_state(request)
    service = _job_service(request)
    settings = _settings(request)
    created: list[JobOut] = []
    errors: list[BulkError] = []

    for name in payload.projects:
        if not is_valid_project_name(name) or state.get_project(name) is None:
            errors.append(BulkError(project=name, code=NOT_FOUND))
            continue
        try:
            job = await service.create_job(name, payload.action, controller.id)
        except ProjectBusy as exc:
            errors.append(BulkError(project=name, code=exc.code))
            continue
        record_audit(
            db,
            user_id=controller.id,
            ip=get_client_ip(request),
            action="job.create",
            target=name,
            result="success",
            details={"action": payload.action, "job_id": job.id},
        )
        created.append(_serialize(job, settings))

    return BulkResponse(jobs=created, errors=errors)


@router.get("/jobs/{job_id}/logs", response_model=None)
def get_job_logs(
    job_id: str,
    _reader: JobReader,
    db: Db,
    request: Request,
) -> EventSourceResponse:
    """Stream one job's persisted log then its live output as SSE."""
    service = _job_service(request)
    if service.get_job(job_id) is None:
        raise ApiError(404, NOT_FOUND, "job not found", {"job_id": job_id})
    return _log_response(
        service,
        job_id,
        is_valid=session_validator(request, db, _settings(request)),
    )


@router.get("/jobs/{job_id}/logs.txt", response_model=None)
def download_job_logs(job_id: str, _reader: JobReader, request: Request) -> PlainTextResponse:
    """Return the persisted log file as a plain-text download.

    Unlike the SSE route this never follows the live broker: it serves the log
    currently on disk so a browser can save it directly without replaying the
    stream. An unknown job is a 404; a job without a file yields an empty body.
    """
    service = _job_service(request)
    if service.get_job(job_id) is None:
        raise ApiError(404, NOT_FOUND, "job not found", {"job_id": job_id})
    return PlainTextResponse(
        service.read_log(job_id),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{job_id}.log"'},
    )


@router.post("/jobs/{job_id}/cancel", response_model=JobOut)
async def cancel_job(
    job_id: str,
    canceller: JobCanceller,
    _csrf: Csrf,
    request: Request,
    db: Db,
) -> JobOut:
    """Cancel a queued/running job; a finished job is a 409."""
    service = _job_service(request)
    job = await service.cancel_job(job_id, user_id=canceller.id)

    record_audit(
        db,
        user_id=canceller.id,
        ip=get_client_ip(request),
        action="job.cancel",
        target=job.project,
        result="success",
        details={"job_id": job.id, "status": job.status},
    )
    return _serialize(job, _settings(request))


__all__ = ["job_log_frames", "router"]
