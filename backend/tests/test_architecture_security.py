"""Architecture and security tests for the web API (SPECS §3, §6, §9).

The web container must never reach Docker, ddev, ``~/.ddev`` or the host
filesystem. The sources are scanned through the AST so a docstring mentioning
Docker is not flagged, while an import or a call is.

The real OpenAPI schema is compared to the closed SPECS §7.5 route list and the
project compose file is inspected for isolation: the agent publishes no port
and carries only the two allowed labels, while web only adds the shared
``hub-socket`` volume. The agent's own tests already assert a 401 without
``X-Hub-Agent-Token`` and a 404 for any unlisted route (``agent/tests``).
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, cast

import yaml
from fastapi import FastAPI

import hub_web
from hub_web.agent_client import AgentClient
from hub_web.config import Settings
from hub_web.main import create_app

FORBIDDEN_MODULES = {"docker", "subprocess"}
FORBIDDEN_PATH_FRAGMENTS = (
    "/var/run/docker.sock",
    "/mnt/ddev-host-config",
    "~/.ddev",
    "/Users/",
    "docker.sock",
)
EXPECTED_PATHS = {"/run/hub/agent.sock", "/run/hub/token"}
EXPECTED_ROUTES = {
    "/api/health",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/me",
    "/api/events",
    "/api/dashboard",
    "/api/metrics/host",
    "/api/projects",
    "/api/projects/{name}",
    "/api/projects/{name}/metrics",
    "/api/projects/{name}/actions",
    "/api/projects/bulk",
    "/api/projects/{name}/logs",
    "/api/projects/{name}/meta",
    "/api/projects/{name}/activity",
    "/api/discovery/rescan",
    "/api/jobs",
    "/api/jobs/{job_id}",
    "/api/jobs/{job_id}/logs",
    "/api/jobs/{job_id}/logs.txt",
    "/api/jobs/{job_id}/cancel",
    "/api/users",
    "/api/users/{user_id}",
    "/api/users/{user_id}/reset-password",
    "/api/users/{user_id}/revoke-sessions",
    "/api/roles",
    "/api/audit",
    "/api/audit/export.csv",
    "/api/settings",
    "/api/profile",
    "/api/profile/password",
    "/api/system/info",
    "/api/openapi.json",
}
AGENT_VOLUMES = {
    "/var/run/docker.sock:/var/run/docker.sock",
    "${HOME}/.ddev:/mnt/ddev-host-config:ro",
    "${HUB_PROJECTS_ROOT}:${HUB_PROJECTS_ROOT}",
    "${HUB_HOST_PROC:-/proc}:/host/proc:ro",
    "${HUB_HOST_ROOT:-/}:/hostfs:ro",
    "hub-socket:/run/hub",
}
ROUTING_ENV = {"VIRTUAL_HOST", "VIRTUAL_PORT", "HTTP_EXPOSE", "HTTPS_EXPOSE"}
COMPOSE_PATH = Path("/var/www/html/.ddev/docker-compose.hub.yaml")


class FakeClient:
    async def health(self) -> bool:
        return True

    async def close(self) -> None:
        return None


def _sources() -> list[Path]:
    root = Path(hub_web.__file__).resolve().parent
    return sorted(root.rglob("*.py"))


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _docstring_ids(tree: ast.Module) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = node.body
        if not body:
            continue
        first = body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            ids.add(id(first.value))
    return ids


def test_web_sources_never_import_docker_or_subprocess() -> None:
    offenders: list[str] = []
    for path in _sources():
        for node in ast.walk(_tree(path)):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                names = [node.module]
            for name in names:
                if name.split(".")[0] in FORBIDDEN_MODULES:
                    offenders.append(f"{path.name}:{name}")
    assert offenders == []


def test_web_sources_never_spawn_processes_or_call_os_system() -> None:
    offenders: list[str] = []
    for path in _sources():
        for node in ast.walk(_tree(path)):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute):
                if func.attr.startswith("create_subprocess_"):
                    offenders.append(f"{path.name}:{func.attr}")
                if (
                    isinstance(func.value, ast.Name)
                    and func.value.id == "os"
                    and func.attr == "system"
                ):
                    offenders.append(f"{path.name}:os.system")
    assert offenders == []


def test_web_sources_contain_no_forbidden_host_paths() -> None:
    offenders: list[str] = []
    for path in _sources():
        tree = _tree(path)
        docstrings = _docstring_ids(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
            ):
                for fragment in FORBIDDEN_PATH_FRAGMENTS:
                    if fragment in node.value:
                        offenders.append(f"{path.name}:{fragment}")
    assert offenders == []


def test_openapi_exposes_exactly_the_closed_route_list() -> None:
    application: FastAPI = create_app(Settings(), agent_client=cast("AgentClient", FakeClient()))

    paths = set(application.openapi()["paths"])

    assert len(EXPECTED_ROUTES) == 33
    assert paths == EXPECTED_ROUTES


def _compose_file() -> Path:
    if COMPOSE_PATH.is_file():
        return COMPOSE_PATH
    return Path(__file__).resolve().parents[2] / ".ddev" / "docker-compose.hub.yaml"


def _service(compose: dict[str, Any], name: str) -> dict[str, Any]:
    services = compose.get("services")
    assert isinstance(services, dict)
    service = services.get(name)
    assert isinstance(service, dict)
    return cast("dict[str, Any]", service)


def _compose() -> dict[str, Any]:
    loaded = yaml.safe_load(_compose_file().read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return cast("dict[str, Any]", loaded)


def test_agent_service_is_unrouted_and_web_only_mounts_the_socket() -> None:
    compose = _compose()
    agent = _service(compose, "hub-agent")
    web = _service(compose, "web")

    assert "ports" not in agent
    assert "expose" not in agent
    assert set(cast("dict[str, str]", agent["labels"])) == {
        "com.ddev.site-name",
        "com.ddev.approot",
    }
    agent_env = cast("list[str]", agent["environment"])
    assert {entry.split("=", 1)[0] for entry in agent_env}.isdisjoint(ROUTING_ENV)
    assert set(cast("list[str]", agent["volumes"])) == AGENT_VOLUMES

    web_volumes = cast("list[str]", web["volumes"])
    assert web_volumes == ["hub-socket:/run/hub"]
    for volume in web_volumes:
        for forbidden in (
            "docker.sock",
            "ddev-host-config",
            "HUB_PROJECTS_ROOT",
            "/hostfs",
            "/host/proc",
        ):
            assert forbidden not in volume


def test_agent_endpoints_are_read_from_settings() -> None:
    settings = Settings()

    assert str(settings.agent_socket) == "/run/hub/agent.sock"
    assert str(settings.agent_token_file) == "/run/hub/token"

    runtime_paths: set[str] = set()
    for path in _sources():
        tree = _tree(path)
        docstrings = _docstring_ids(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and node.value.startswith("/run/")
            ):
                runtime_paths.add(node.value)

    assert runtime_paths == EXPECTED_PATHS
