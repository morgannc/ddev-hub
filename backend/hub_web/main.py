"""DDEV Hub web API.

The FastAPI application exposes the health and event-stream endpoints. Settings
are loaded from the environment when the app is built, but no database
connection is opened and no table is created here: schema changes go through
Alembic in the API daemon script.

The agent client is created in the lifespan, not at import time, and its
constructor does not touch the socket or the token file. A down agent never
prevents the web API from starting.

Every error leaves through one normalised envelope; security headers are added
by a raw ASGI middleware so the SSE stream is never buffered.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session as DbSession
from sse_starlette.sse import EventSourceResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .agent_client import AgentClient
from .auth import LoginRateLimiter
from .config import Settings, get_settings
from .db import (
    SessionLocal,
    configure_session_factory,
    create_engine_from_settings,
    get_db,
)
from .dependencies import get_current_user
from .errors import (
    CONFLICT,
    FORBIDDEN,
    INTERNAL_ERROR,
    METHOD_NOT_ALLOWED,
    NOT_FOUND,
    NOT_READY,
    RATE_LIMITED,
    UNAUTHORIZED,
    VALIDATION_ERROR,
    ApiError,
    error_response,
)
from .jobs import JobService
from .middleware import SecurityHeadersMiddleware
from .models import User
from .routes.audit import router as audit_router
from .routes.auth import router as auth_router
from .routes.dashboard import router as dashboard_router
from .routes.events import build_event_response
from .routes.jobs import router as jobs_router
from .routes.profile import router as profile_router
from .routes.projects import router as projects_router
from .routes.settings import router as settings_router
from .routes.stream import session_validator
from .routes.system import router as system_router
from .routes.users import router as users_router
from .settings_store import load_excluded_projects
from .state import LiveState

logger = logging.getLogger(__name__)


def warn_if_exposed(settings: Settings, log: logging.Logger = logger) -> None:
    """Log one explicit warning when the hub is publicly exposed unfiltered."""
    if not settings.exposure_warning:
        return
    log.warning(
        "HUB_ALLOWED_IPS is empty while HUB_PUBLIC_URL (%s) is publicly reachable: "
        "DDEV Hub is exposed with no IP filtering. Put the hub behind a VPN and set "
        "HUB_ALLOWED_IPS to your VPN or office IP/CIDR ranges, then restart, before "
        "real use.",
        settings.public_url,
    )


_HTTP_ERRORS: dict[int, tuple[str, str]] = {
    401: (UNAUTHORIZED, "unauthorized"),
    403: (FORBIDDEN, "forbidden"),
    404: (NOT_FOUND, "not found"),
    405: (METHOD_NOT_ALLOWED, "method not allowed"),
    409: (CONFLICT, "conflict"),
    429: (RATE_LIMITED, "rate limited"),
}


def create_app(
    settings: Settings | None = None,
    agent_client: AgentClient | None = None,
    live_state: LiveState | None = None,
    login_rate_limiter: LoginRateLimiter | None = None,
    ip_rate_limiter: LoginRateLimiter | None = None,
    job_service: JobService | None = None,
) -> FastAPI:
    """Build the web application from explicit dependencies.

    ``settings`` defaults to the process settings; ``agent_client`` lets tests
    inject a fake and defaults to a real Unix-socket client created lazily by
    the lifespan. ``live_state`` is likewise injectable; when omitted it is
    built from the real client only, so an injected fake client never starts a
    background loop that would touch the socket.

    In production (no client, state or job service injected) the lifespan
    configures the database engine and starts a :class:`JobService` bound to
    the real client and live state, exposing it as ``app.state.job_service``.
    An injected service is used as-is; injected fakes without a service leave
    it unset so the job routes answer 503 ``web.not_ready``.

    Building the app never opens the socket, reads the token or connects to
    the database.
    """
    app_settings = get_settings() if settings is None else settings
    injected_dependencies = agent_client is not None or live_state is not None

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        warn_if_exposed(application.state.settings)
        state: LiveState | None = application.state.live_state
        own_client = application.state.agent_client is None
        if own_client:
            application.state.agent_client = AgentClient(application.state.settings)
        client: AgentClient = application.state.agent_client
        own_state = state is None and own_client
        if own_state:
            state = LiveState(application.state.settings, client)
            application.state.live_state = state
        if state is not None:
            # The database is authoritative for exclusions, including when a
            # state was injected: the lifespan replaces any manual set with the
            # persisted list before the first read or event can escape.
            state.set_excluded_projects(load_excluded_projects(application.state.settings))
            await state.start()

        job_service_instance: JobService | None = application.state.job_service
        own_job_service = False
        if job_service_instance is None and not injected_dependencies and state is not None:
            configure_session_factory(create_engine_from_settings(application.state.settings))
            job_service_instance = JobService(
                application.state.settings,
                client,
                state,
                SessionLocal,
            )
            application.state.job_service = job_service_instance
            await job_service_instance.start()
            own_job_service = True

        try:
            yield
        finally:
            if own_job_service and job_service_instance is not None:
                await job_service_instance.stop()
                application.state.job_service = None
            if state is not None:
                await state.stop()
            await client.close()
            application.state.agent_client = None
            if own_state:
                application.state.live_state = None

    application = FastAPI(
        title="DDEV Hub API",
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    application.state.settings = app_settings
    # Injected dependencies are available even without running the lifespan
    # (the in-process TestClient only runs it as a context manager).
    application.state.agent_client = agent_client
    application.state.live_state = live_state
    application.state.job_service = job_service
    application.state.login_rate_limiter = (
        login_rate_limiter if login_rate_limiter is not None else LoginRateLimiter()
    )
    application.state.ip_rate_limiter = (
        ip_rate_limiter
        if ip_rate_limiter is not None
        else LoginRateLimiter(max_attempts=20, window_seconds=900.0)
    )
    application.add_middleware(SecurityHeadersMiddleware)
    application.include_router(auth_router)
    application.include_router(users_router)
    application.include_router(audit_router)
    application.include_router(jobs_router)
    application.include_router(projects_router)
    application.include_router(dashboard_router)
    application.include_router(settings_router)
    application.include_router(profile_router)
    application.include_router(system_router)

    @application.exception_handler(ApiError)
    async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
        """Render an :class:`ApiError` with its own status and envelope."""
        return error_response(exc.status_code, exc.code, exc.message, exc.params)

    @application.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Render a 422 without echoing the submitted input.

        ``input`` and ``ctx`` are dropped on purpose: they can contain the raw
        request value (a password, for example) and are never safe to return.
        """
        errors: list[dict[str, object]] = [
            {"type": error["type"], "loc": list(error["loc"]), "msg": error["msg"]}
            for error in exc.errors()
        ]
        return error_response(
            422,
            VALIDATION_ERROR,
            "validation error",
            {"errors": errors},
        )

    @application.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Map HTTP exceptions to the stable error codes."""
        code, message = _HTTP_ERRORS.get(exc.status_code, ("web.http_error", "http error"))
        return error_response(exc.status_code, code, message)

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """Log the failure and never leak internal detail to the client."""
        logger.exception("unhandled error on %s %s", request.method, request.url.path)
        return error_response(500, INTERNAL_ERROR, "internal server error")

    @application.get("/api/health")
    async def health(request: Request) -> dict[str, str]:
        """Liveness probe used by the frontend and the DDEV healthcheck."""
        client: AgentClient | None = getattr(request.app.state, "agent_client", None)
        agent_status = "down"
        if client is not None:
            try:
                if await client.health():
                    agent_status = "ok"
            except Exception:
                agent_status = "down"
        return {"web": "ok", "agent": agent_status}

    @application.get("/api/events", response_model=None)
    async def events(
        request: Request,
        db: Annotated[DbSession, Depends(get_db)],
        user: Annotated[User, Depends(get_current_user)],
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    ) -> EventSourceResponse:
        """Stream live updates as Server-Sent Events.

        Any authenticated user (Viewer included) may subscribe; the browser
        ``EventSource`` sends the ``hub_session`` cookie automatically. GET is a
        safe method, so no CSRF token is required. ``Last-Event-ID`` is
        optional; a non-integer value is treated as if it were absent. Without
        a ready ``LiveState`` (tests without lifespan) the route raises
        ``web.not_ready`` through the normalised handler. The open stream
        revalidates the session periodically and closes when it is revoked.
        """
        _ = user
        live_state: LiveState | None = getattr(request.app.state, "live_state", None)
        if live_state is None:
            raise ApiError(503, NOT_READY, "live state not ready")
        parsed_id: int | None = None
        if last_event_id is not None:
            try:
                parsed_id = int(last_event_id)
            except ValueError:
                parsed_id = None
        settings: Settings = request.app.state.settings
        return build_event_response(
            live_state,
            parsed_id,
            is_valid=session_validator(request, db, settings),
        )

    return application


app = create_app()
