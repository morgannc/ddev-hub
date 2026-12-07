"""Unit tests for hub_web.agent_client.

Every test uses ``httpx.MockTransport``; the real Unix socket is never opened
and neither Docker nor ddev is involved.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from hub_web.agent_client import (
    TOKEN_HEADER,
    AgentAuthError,
    AgentClient,
    AgentError,
    AgentProtocolError,
    AgentUnavailable,
)
from hub_web.config import Settings

Handler = Callable[[httpx.Request], httpx.Response]

NDJSON_HEADERS = {"content-type": "application/x-ndjson"}


def _settings(tmp_path: Path, token: str = "token-one") -> Settings:
    token_file = tmp_path / "token"
    token_file.write_text(token, encoding="ascii")
    return Settings(
        agent_socket=tmp_path / "agent.sock",
        agent_token_file=token_file,
    )


def _client(settings: Settings, handler: Handler) -> AgentClient:
    return AgentClient(settings, transport=httpx.MockTransport(handler))


async def test_health_ok_returns_true(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/health"
        return httpx.Response(200, json={"status": "ok", "name": "hub-agent"})

    client = _client(_settings(tmp_path), handler)
    try:
        assert await client.health() is True
    finally:
        await client.close()


async def test_health_server_error_returns_false(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            500,
            json={"error": {"code": "agent.internal", "message": "boom"}},
        )

    client = _client(_settings(tmp_path), handler)
    try:
        assert await client.health() is False
    finally:
        await client.close()


async def test_health_connection_error_returns_false(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = _client(_settings(tmp_path), handler)
    try:
        assert await client.health() is False
    finally:
        await client.close()


async def test_health_missing_token_returns_false(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.agent_token_file.unlink()

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be sent without a token")

    client = _client(settings, handler)
    try:
        assert await client.health() is False
    finally:
        await client.close()


async def test_async_handler_is_supported(tmp_path: Path) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "ok"})

    client = AgentClient(_settings(tmp_path), transport=httpx.MockTransport(handler))
    try:
        assert await client.health() is True
    finally:
        await client.close()


async def test_token_header_is_sent_and_rotated(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers[TOKEN_HEADER])
        return httpx.Response(200, json={})

    client = _client(settings, handler)
    try:
        await client.system()
        settings.agent_token_file.write_text("token-two", encoding="ascii")
        await client.system()
    finally:
        await client.close()

    assert seen == ["token-one", "token-two"]


async def test_non_ascii_token_is_unavailable(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.agent_token_file.write_bytes(b"\xff\xfe")

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be sent without a token")

    client = _client(settings, handler)
    try:
        with pytest.raises(AgentUnavailable):
            await client.system()
    finally:
        await client.close()


async def test_list_projects_parses_projects(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/projects"
        return httpx.Response(
            200,
            json={"projects": [{"name": "alpha"}, {"name": "beta", "self": True}]},
        )

    client = _client(_settings(tmp_path), handler)
    try:
        projects = await client.list_projects()
    finally:
        await client.close()

    assert [project["name"] for project in projects] == ["alpha", "beta"]


async def test_list_projects_rejects_missing_list(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": True})

    client = _client(_settings(tmp_path), handler)
    try:
        with pytest.raises(AgentProtocolError):
            await client.list_projects()
    finally:
        await client.close()


async def test_get_project_uses_encoded_path(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/projects/hub-e2e"
        return httpx.Response(200, json={"name": "hub-e2e", "status": "running"})

    client = _client(_settings(tmp_path), handler)
    try:
        project = await client.get_project("hub-e2e")
    finally:
        await client.close()

    assert project == {"name": "hub-e2e", "status": "running"}


async def test_system_calls_system_route(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/system"
        return httpx.Response(200, json={"ddev_version": "v1.25.5", "cpu_count": 8})

    client = _client(_settings(tmp_path), handler)
    try:
        system = await client.system()
    finally:
        await client.close()

    assert system["ddev_version"] == "v1.25.5"


async def test_rescan_posts_to_rescan(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/rescan"
        return httpx.Response(200, json={"status": "ok", "count": 3})

    client = _client(_settings(tmp_path), handler)
    try:
        result = await client.rescan()
    finally:
        await client.close()

    assert result == {"status": "ok", "count": 3}


async def test_unauthorized_raises_auth_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"code": "agent.unauthorized", "message": "unauthorized"}},
        )

    client = _client(_settings(tmp_path), handler)
    try:
        with pytest.raises(AgentAuthError) as exc_info:
            await client.system()
    finally:
        await client.close()

    error = exc_info.value
    assert isinstance(error, AgentError)
    assert error.status_code == 401
    assert error.code == "agent.unauthorized"
    assert error.message == "unauthorized"


@pytest.mark.parametrize(
    ("status", "code", "message"),
    [
        (404, "agent.not_found", "not found"),
        (409, "agent.project_busy", "project busy"),
        (422, "agent.invalid", "invalid parameters"),
    ],
)
async def test_error_envelope_is_parsed(
    tmp_path: Path,
    status: int,
    code: str,
    message: str,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            json={
                "error": {
                    "code": code,
                    "message": message,
                    "params": {"name": "hub-e2e"},
                }
            },
        )

    client = _client(_settings(tmp_path), handler)
    try:
        with pytest.raises(AgentError) as exc_info:
            await client.get_project("hub-e2e")
    finally:
        await client.close()

    error = exc_info.value
    assert error.status_code == status
    assert error.code == code
    assert error.message == message
    assert error.params == {"name": "hub-e2e"}


async def test_error_without_envelope_falls_back(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": [{"loc": ["query", "service"]}]})

    client = _client(_settings(tmp_path), handler)
    try:
        with pytest.raises(AgentError) as exc_info:
            await client.get_project("hub-e2e")
    finally:
        await client.close()

    error = exc_info.value
    assert error.status_code == 422
    assert error.code == "agent.http_error"
    assert error.params == {}


async def test_stream_events_parses_ndjson_and_skips_blank_lines(tmp_path: Path) -> None:
    body = (
        b'{"type":"heartbeat","timestamp":"2026-12-01T15:00:00+00:00"}\n'
        b"\n"
        b'{"type":"project.removed","name":"hub-e2e"}\n'
        b"   \n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/events"
        return httpx.Response(200, content=body, headers=NDJSON_HEADERS)

    client = _client(_settings(tmp_path), handler)
    events: list[dict[str, object]] = []
    try:
        async for event in client.stream_events():
            events.append(event)
    finally:
        await client.close()

    assert [event["type"] for event in events] == ["heartbeat", "project.removed"]


async def test_stream_invalid_ndjson_raises_protocol_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b'{"type":"heartbeat"}\nnot json\n',
            headers=NDJSON_HEADERS,
        )

    client = _client(_settings(tmp_path), handler)
    try:
        with pytest.raises(AgentProtocolError):
            async for _ in client.stream_events():
                pass
    finally:
        await client.close()


async def test_stream_action_posts_and_parses(tmp_path: Path) -> None:
    body = (
        b'{"type":"line","stream":"stdout","line":"Starting hub-e2e..."}\n'
        b'{"type":"exit","code":0}\n'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/projects/hub-e2e/restart"
        return httpx.Response(200, content=body, headers=NDJSON_HEADERS)

    client = _client(_settings(tmp_path), handler)
    events: list[dict[str, object]] = []
    try:
        async for event in client.stream_action("hub-e2e", "restart"):
            events.append(event)
    finally:
        await client.close()

    assert [event["type"] for event in events] == ["line", "exit"]
    assert events[-1]["code"] == 0


async def test_stream_action_rejects_unknown_action(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("an unknown action must not send a request")

    client = _client(_settings(tmp_path), handler)
    try:
        with pytest.raises(ValueError, match="unsupported action"):
            client.stream_action("hub-e2e", "delete")
    finally:
        await client.close()


async def test_stream_logs_uses_encoded_query_params(tmp_path: Path) -> None:
    body = b'{"type":"line","stream":"stdout","line":"log line"}\n'

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/projects/hub-e2e/logs"
        assert request.url.params["service"] == "web worker"
        assert request.url.params["tail"] == "50"
        return httpx.Response(200, content=body, headers=NDJSON_HEADERS)

    client = _client(_settings(tmp_path), handler)
    events: list[dict[str, object]] = []
    try:
        async for event in client.stream_logs("hub-e2e", "web worker", 50):
            events.append(event)
    finally:
        await client.close()

    assert events == [{"type": "line", "stream": "stdout", "line": "log line"}]


async def test_stream_error_response_raises_agent_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409,
            json={"error": {"code": "agent.project_busy", "message": "project busy"}},
        )

    client = _client(_settings(tmp_path), handler)
    try:
        with pytest.raises(AgentError) as exc_info:
            async for _ in client.stream_action("hub-e2e", "start"):
                pass
    finally:
        await client.close()

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "agent.project_busy"


async def test_connection_error_raises_unavailable(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = _client(_settings(tmp_path), handler)
    try:
        with pytest.raises(AgentUnavailable) as exc_info:
            await client.system()
    finally:
        await client.close()

    assert exc_info.value.retryable is True


async def test_read_timeout_raises_unavailable(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    client = _client(_settings(tmp_path), handler)
    try:
        with pytest.raises(AgentUnavailable):
            await client.system()
    finally:
        await client.close()


async def test_errors_never_include_the_token(tmp_path: Path) -> None:
    settings = _settings(tmp_path, token="super-secret-token")

    def unauthorized(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"code": "agent.unauthorized", "message": "unauthorized"}},
        )

    client = _client(settings, unauthorized)
    try:
        with pytest.raises(AgentAuthError) as exc_info:
            await client.system()
    finally:
        await client.close()

    assert "super-secret-token" not in str(exc_info.value)
    assert "super-secret-token" not in repr(exc_info.value)
