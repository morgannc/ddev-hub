"""Tests for the normalised error envelope (SPECS §7.5).

Each test builds its own app with fake dependencies: no socket, Docker or ddev
is touched. The routes are test-only and never part of the production app.
"""

from __future__ import annotations

from typing import cast

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from hub_web.agent_client import AgentClient
from hub_web.config import Settings
from hub_web.errors import ApiError
from hub_web.main import create_app


class FakeClient:
    async def health(self) -> bool:
        return True

    async def close(self) -> None:
        return None


class Credentials(BaseModel):
    password: int


def _app() -> FastAPI:
    application = create_app(Settings(), agent_client=cast("AgentClient", FakeClient()))

    @application.get("/api/test/api-error")
    async def api_error_route() -> None:
        raise ApiError(
            409,
            "web.conflict",
            "project busy",
            {"project": "alpha"},
            retryable=True,
        )

    @application.get("/api/test/validate")
    async def validate_route(value: int) -> dict[str, int]:
        return {"value": value}

    @application.post("/api/test/validate-body")
    async def validate_body_route(payload: Credentials) -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/api/test/boom")
    async def boom_route() -> None:
        raise RuntimeError("secret internal detail")

    return application


def _error_body(response_body: object) -> dict[str, object]:
    assert isinstance(response_body, dict)
    error = response_body["error"]
    assert isinstance(error, dict)
    return cast("dict[str, object]", error)


def test_api_error_uses_its_status_and_envelope() -> None:
    response = TestClient(_app()).get("/api/test/api-error")

    assert response.status_code == 409
    error = _error_body(response.json())
    assert error == {
        "code": "web.conflict",
        "message": "project busy",
        "params": {"project": "alpha"},
    }


def test_unknown_route_returns_404_envelope() -> None:
    response = TestClient(_app()).get("/api/does-not-exist")

    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "web.not_found", "message": "not found", "params": {}}
    }
    assert response.headers["content-type"].startswith("application/json")


def test_validation_error_is_422_without_input_or_context() -> None:
    response = TestClient(_app()).get("/api/test/validate", params={"value": "not-an-int"})

    assert response.status_code == 422
    error = _error_body(response.json())
    assert error["code"] == "web.validation_error"
    assert error["message"] == "validation error"
    params = error["params"]
    assert isinstance(params, dict)
    errors = params["errors"]
    assert isinstance(errors, list)
    assert errors
    for item in errors:
        assert isinstance(item, dict)
        assert set(item) == {"type", "loc", "msg"}
    assert "input" not in response.text
    assert "ctx" not in response.text


def test_validation_error_never_echoes_a_submitted_password() -> None:
    response = TestClient(_app()).post(
        "/api/test/validate-body", json={"password": "hunter2-secret"}
    )

    assert response.status_code == 422
    assert "hunter2-secret" not in response.text
    assert _error_body(response.json())["code"] == "web.validation_error"


def test_unhandled_exception_returns_500_without_detail() -> None:
    client = TestClient(_app(), raise_server_exceptions=False)

    response = client.get("/api/test/boom")

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "web.internal_error",
            "message": "internal server error",
            "params": {},
        }
    }
    assert "secret internal detail" not in response.text


def test_method_not_allowed_returns_405_envelope() -> None:
    response = TestClient(_app()).post("/api/health")

    assert response.status_code == 405
    assert response.json() == {
        "error": {
            "code": "web.method_not_allowed",
            "message": "method not allowed",
            "params": {},
        }
    }
