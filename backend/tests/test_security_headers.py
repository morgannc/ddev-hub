"""Tests for security headers and the raw ASGI middleware.

No agent socket is opened: the live state is a fake yielding one event so the
SSE headers can be inspected without a real stream.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import cast

from fastapi import Request
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route

from hub_web.agent_client import AgentClient
from hub_web.config import Settings
from hub_web.dependencies import get_current_user
from hub_web.main import create_app
from hub_web.middleware import SecurityHeadersMiddleware
from hub_web.models import User
from hub_web.state import LiveState


class FakeClient:
    async def health(self) -> bool:
        return True

    async def close(self) -> None:
        return None


class FakeLiveState:
    async def subscribe(
        self, last_event_id: int | None = None
    ) -> AsyncIterator[tuple[int, dict[str, object]]]:
        _ = last_event_id
        yield 1, {"type": "heartbeat"}


def _healthy_client() -> TestClient:
    application = create_app(Settings(), agent_client=cast("AgentClient", FakeClient()))
    return TestClient(application)


def _sse_client() -> TestClient:
    application = create_app(
        Settings(),
        agent_client=cast("AgentClient", FakeClient()),
        live_state=cast("LiveState", FakeLiveState()),
    )

    def fake_user() -> User:
        return User(
            email="user@example.com",
            name="User",
            password_hash="hash",
            role="viewer",
            language="en",
            active=True,
            must_change_password=False,
        )

    application.dependency_overrides[get_current_user] = fake_user
    return TestClient(application)


def test_health_carries_the_baseline_security_headers() -> None:
    response = _healthy_client().get("/api/health")

    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "same-origin"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["content-security-policy"] == (
        "default-src 'none'; frame-ancestors 'none'"
    )


def test_hsts_is_absent_over_plain_http() -> None:
    response = _healthy_client().get("/api/health")

    assert "strict-transport-security" not in response.headers


def test_hsts_is_present_when_forwarded_proto_is_https() -> None:
    response = _healthy_client().get("/api/health", headers={"X-Forwarded-Proto": "https"})

    assert response.headers["strict-transport-security"] == ("max-age=31536000; includeSubDomains")


def test_hsts_is_present_on_a_tls_scope() -> None:
    application = create_app(Settings(), agent_client=cast("AgentClient", FakeClient()))
    response = TestClient(application, base_url="https://testserver").get("/api/health")

    assert "strict-transport-security" in response.headers


def test_sse_response_keeps_its_stream_headers() -> None:
    with _sse_client().stream("GET", "/api/events") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-content-type-options"] == "nosniff"


def test_existing_headers_are_not_overwritten() -> None:
    async def endpoint(request: Request) -> Response:
        _ = request
        return PlainTextResponse(
            "ok",
            headers={
                "X-Frame-Options": "SAMEORIGIN",
                "Content-Security-Policy": "default-src 'self'",
            },
        )

    application = Starlette(routes=[Route("/api/anything", endpoint)])
    application.add_middleware(SecurityHeadersMiddleware)

    response = TestClient(application).get("/api/anything")

    assert response.headers["x-frame-options"] == "SAMEORIGIN"
    assert response.headers["content-security-policy"] == "default-src 'self'"
    assert response.headers["x-content-type-options"] == "nosniff"
