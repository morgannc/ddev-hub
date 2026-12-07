"""DDEV Hub agent API (SPECS §5.2).

The agent exposes a closed list of authenticated routes: health, system, the
cached project list, one project, the NDJSON event stream, a rescan trigger,
the three project actions and the log follow stream.
Every other path is a 404 and every route requires the
``X-Hub-Agent-Token`` header.

``create_app`` accepts an already-built runtime so tests can inject fakes; when
neither a runtime nor a state is provided it builds the production runtime and
starts the background loops through the FastAPI lifespan. A test app built
without a runtime never starts anything.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exception_handlers import http_exception_handler as default_http_exception_handler
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from hub_agent.config import AgentSettings
from hub_agent.ddev_runner import ActionRunner, ActionState, LogRunner
from hub_agent.events import event_stream, format_ndjson
from hub_agent.models import ProjectState, SystemInfo
from hub_agent.runtime import AgentRuntime
from hub_agent.security import (
    ActionForbidden,
    ActionNotFound,
    AgentUnauthorized,
    ProjectBusy,
    is_valid_project_name,
    require_agent_token,
    validate_action_target,
)
from hub_agent.state import StateView, build_default_runtime
from hub_agent.system import DefaultSystemProbe, SystemProbe

logger = logging.getLogger("hub_agent.main")

NDJSON_MEDIA_TYPE = "application/x-ndjson"
STREAM_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}

UNAUTHORIZED_BODY = {
    "error": {
        "code": "agent.unauthorized",
        "message": "unauthorized",
    }
}

NOT_FOUND_BODY = {
    "error": {
        "code": "agent.not_found",
        "message": "not found",
    }
}

PROJECT_NOT_FOUND_BODY = {
    "error": {
        "code": "agent.project_not_found",
        "message": "project not found",
    }
}

PROJECT_FORBIDDEN_BODY = {
    "error": {
        "code": "agent.project_forbidden",
        "message": "project forbidden",
    }
}

PROJECT_BUSY_BODY = {
    "error": {
        "code": "agent.project_busy",
        "message": "project busy",
    }
}


def create_app(
    settings: AgentSettings | None = None,
    probe: SystemProbe | None = None,
    state: StateView | None = None,
    runtime: AgentRuntime | None = None,
    action_runner: ActionRunner | None = None,
    log_runner: LogRunner | None = None,
) -> FastAPI:
    """Build the agent application from explicit dependencies."""
    agent_settings = AgentSettings.from_env() if settings is None else settings
    system_probe: SystemProbe = DefaultSystemProbe(agent_settings) if probe is None else probe

    if runtime is None:
        if state is None:
            runtime = build_default_runtime(agent_settings)
            state = runtime.state
    elif state is None:
        state = runtime.state

    assert state is not None

    actions = (
        action_runner
        if action_runner is not None
        else ActionRunner(agent_settings, cast("ActionState", state))
    )
    logs = LogRunner(agent_settings) if log_runner is None else log_runner

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if runtime is not None:
            await runtime.start()
        try:
            yield
        finally:
            if runtime is not None:
                await runtime.stop()

    application = FastAPI(
        title="DDEV Hub agent",
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    application.state.settings = agent_settings
    application.state.probe = system_probe
    application.state.agent = state
    application.state.runtime = runtime
    application.state.action_runner = actions
    application.state.log_runner = logs

    @application.exception_handler(AgentUnauthorized)
    async def unauthorized_handler(request: Request, exc: AgentUnauthorized) -> JSONResponse:
        return JSONResponse(status_code=401, content=UNAUTHORIZED_BODY)

    @application.exception_handler(ActionNotFound)
    async def action_not_found_handler(request: Request, exc: ActionNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content=PROJECT_NOT_FOUND_BODY)

    @application.exception_handler(ActionForbidden)
    async def action_forbidden_handler(request: Request, exc: ActionForbidden) -> JSONResponse:
        return JSONResponse(status_code=403, content=PROJECT_FORBIDDEN_BODY)

    @application.exception_handler(ProjectBusy)
    async def project_busy_handler(request: Request, exc: ProjectBusy) -> JSONResponse:
        return JSONResponse(status_code=409, content=PROJECT_BUSY_BODY)

    @application.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> Response:
        if exc.status_code == 404:
            return JSONResponse(status_code=404, content=NOT_FOUND_BODY)
        return await default_http_exception_handler(request, exc)

    @application.get("/v1/health")
    async def health(_: None = Depends(require_agent_token)) -> dict[str, str]:
        return {"status": "ok", "name": "hub-agent"}

    @application.get("/v1/system", response_model=SystemInfo)
    async def system(request: Request, _: None = Depends(require_agent_token)) -> SystemInfo:
        probe_instance: SystemProbe = request.app.state.probe
        return await probe_instance.collect()

    @application.get("/v1/projects")
    async def projects(
        request: Request,
        _: None = Depends(require_agent_token),
    ) -> dict[str, list[ProjectState]]:
        agent: StateView = request.app.state.agent
        return {"projects": agent.snapshot()}

    @application.get("/v1/projects/{name}", response_model=ProjectState)
    async def project(
        name: str,
        request: Request,
        _: None = Depends(require_agent_token),
    ) -> ProjectState:
        agent: StateView = request.app.state.agent
        if not is_valid_project_name(name):
            raise HTTPException(status_code=404)
        found = agent.get(name)
        if found is None:
            raise HTTPException(status_code=404)
        return found

    @application.get("/v1/events")
    async def events(
        request: Request,
        _: None = Depends(require_agent_token),
    ) -> StreamingResponse:
        agent: StateView = request.app.state.agent
        return StreamingResponse(
            event_stream(agent.event_bus),
            media_type=NDJSON_MEDIA_TYPE,
            headers=dict(STREAM_HEADERS),
        )

    def action_response(action: str, name: str, request: Request) -> Response:
        """Validate, reserve, then stream one action as NDJSON.

        The reservation is taken before the response object exists so a busy
        project yields a real 409 instead of a failure after headers were sent.
        """
        agent: StateView = request.app.state.agent
        runner: ActionRunner = request.app.state.action_runner
        entry = validate_action_target(agent_settings, agent.registry_snapshot(), name)
        runner.reserve(name)

        async def generate() -> AsyncIterator[str]:
            try:
                async for event in runner.stream_action(name, action, entry, reserved=True):
                    yield format_ndjson(event)
            except Exception as exc:
                logger.warning("action %s failed (%s)", action, type(exc).__name__)
                yield format_ndjson({"type": "exit", "code": 1, "error": "action_failed"})
            finally:
                runner.release(name)

        try:
            return StreamingResponse(
                generate(),
                media_type=NDJSON_MEDIA_TYPE,
                headers=dict(STREAM_HEADERS),
            )
        except Exception:
            runner.release(name)
            raise

    @application.post("/v1/projects/{name}/start")
    async def start_project(
        name: str,
        request: Request,
        _: None = Depends(require_agent_token),
    ) -> Response:
        return action_response("start", name, request)

    @application.post("/v1/projects/{name}/stop")
    async def stop_project(
        name: str,
        request: Request,
        _: None = Depends(require_agent_token),
    ) -> Response:
        return action_response("stop", name, request)

    @application.post("/v1/projects/{name}/restart")
    async def restart_project(
        name: str,
        request: Request,
        _: None = Depends(require_agent_token),
    ) -> Response:
        return action_response("restart", name, request)

    @application.get("/v1/projects/{name}/logs")
    async def project_logs(
        name: str,
        request: Request,
        service: str = Query(..., pattern=r"^[a-z0-9_-]+$"),
        tail: int = Query(200, ge=1, le=agent_settings.logs_tail_max),
        _: None = Depends(require_agent_token),
    ) -> StreamingResponse:
        agent: StateView = request.app.state.agent
        runner: LogRunner = request.app.state.log_runner
        if not is_valid_project_name(name):
            raise HTTPException(status_code=404)
        entry = agent.registry_snapshot().get(name)
        if entry is None:
            raise HTTPException(status_code=404)

        async def log_lines() -> AsyncIterator[str]:
            async for event in runner.stream_logs(entry, service, tail):
                yield format_ndjson(event)

        return StreamingResponse(
            log_lines(),
            media_type=NDJSON_MEDIA_TYPE,
            headers=dict(STREAM_HEADERS),
        )

    @application.post("/v1/rescan")
    async def rescan(
        request: Request,
        _: None = Depends(require_agent_token),
    ) -> dict[str, object]:
        agent: StateView = request.app.state.agent
        projects = await agent.rescan()
        return {"status": "ok", "count": len(projects)}

    return application


app = create_app()
