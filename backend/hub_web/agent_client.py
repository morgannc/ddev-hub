"""HTTP client for the DDEV Hub agent over the shared Unix socket.

The web container has no Docker or ddev access: every host read and every
action goes through this client, which speaks the closed agent protocol
documented in ``docs/AGENT_API.md``.

The client never imports ``docker``, never runs a shell and never reads
``~/.ddev`` or project folders. It only opens the Unix socket and the shared
token file. The token is read again on every request so a rotation is picked
up without a restart, and it is never placed in a log or an exception.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import NoReturn, cast
from urllib.parse import quote

import httpx

from .config import Settings

TOKEN_HEADER = "X-Hub-Agent-Token"

_CONNECT_TIMEOUT_SECONDS = 5.0
# A rescan reloads the registry and refreshes the cache; it is a heavier admin
# action than a plain read, so it gets a wider read timeout than other JSON
# calls while still staying bounded.
_RESCAN_TIMEOUT_SECONDS = 120.0
_ACTIONS = frozenset({"start", "stop", "restart"})


class AgentUnavailable(Exception):
    """The agent cannot be reached, or no usable token is available.

    The API maps this error to HTTP 502. It is retryable: the agent may be
    restarting, the socket may not exist yet, or the token may be rotating.
    """

    retryable = True


class AgentError(Exception):
    """The agent answered with a handled error envelope.

    ``code`` is the stable key the frontend translates, ``message`` is the
    English fallback and ``params`` carries any interpolation values.
    """

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        params: Mapping[str, object] | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.params: dict[str, object] = dict(params) if params is not None else {}
        detail = f"agent error {status_code}"
        if code:
            detail += f" {code}"
        if message:
            detail += f": {message}"
        super().__init__(detail)


class AgentAuthError(AgentError):
    """The agent rejected the request token (HTTP 401)."""


class AgentProtocolError(Exception):
    """The agent returned invalid JSON or an unexpected NDJSON line."""


def _decode_json_object(raw: str) -> dict[str, object]:
    """Parse one JSON object, raising :class:`AgentProtocolError` otherwise."""
    try:
        parsed: object = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AgentProtocolError("invalid JSON response") from exc
    if not isinstance(parsed, dict):
        raise AgentProtocolError("unexpected JSON response")
    return cast("dict[str, object]", parsed)


def _extract_error(response: httpx.Response) -> tuple[str, str, dict[str, object]]:
    """Read ``{"error":{"code","message","params"}}`` from an error response.

    The agent always uses this envelope for its own errors. FastAPI's 422
    validation bodies use ``detail`` instead, so an unrecognised body falls
    back to a generic code rather than failing to build an exception.
    """
    try:
        payload: object = response.json()
    except ValueError:
        return "agent.http_error", f"HTTP {response.status_code}", {}
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            code = error.get("code")
            message = error.get("message")
            raw_params = error.get("params")
            params = (
                cast("dict[str, object]", dict(raw_params)) if isinstance(raw_params, dict) else {}
            )
            return (
                code if isinstance(code, str) else "",
                message if isinstance(message, str) else "",
                params,
            )
    return "agent.http_error", f"HTTP {response.status_code}", {}


def _project_path(name: str) -> str:
    """Build an escaped project path segment."""
    return f"/v1/projects/{quote(name, safe='')}"


class AgentClient:
    """Async client for the agent's closed HTTP API over a Unix socket."""

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        if transport is None:
            transport = httpx.AsyncHTTPTransport(uds=str(settings.agent_socket))
        self._client = httpx.AsyncClient(
            base_url="http://localhost",
            transport=transport,
        )
        self._json_timeout = httpx.Timeout(
            settings.agent_timeout_seconds, connect=_CONNECT_TIMEOUT_SECONDS
        )
        # Streams (events, actions, followed logs) never time out on read.
        self._stream_timeout = httpx.Timeout(None, connect=_CONNECT_TIMEOUT_SECONDS)

    async def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self._client.aclose()

    def _read_token(self) -> str:
        """Return the current token, or raise :class:`AgentUnavailable`.

        The file is read on every request (rotation). A missing, empty or
        non-ASCII file means there is no usable token. The value itself is
        never included in an error message.
        """
        token_file: Path = self._settings.agent_token_file
        try:
            token = token_file.read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError) as exc:
            raise AgentUnavailable("agent token unavailable") from exc
        if not token:
            raise AgentUnavailable("agent token unavailable")
        return token

    def _auth_headers(self) -> dict[str, str]:
        return {TOKEN_HEADER: self._read_token()}

    async def _raise_for_status(self, response: httpx.Response) -> NoReturn:
        """Turn an error response into ``AgentAuthError`` or ``AgentError``."""
        await response.aread()
        code, message, params = _extract_error(response)
        error_type = AgentAuthError if response.status_code == 401 else AgentError
        raise error_type(
            status_code=response.status_code,
            code=code,
            message=message,
            params=params,
        )

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        timeout: httpx.Timeout | None = None,
    ) -> dict[str, object]:
        headers = self._auth_headers()
        try:
            response = await self._client.request(
                method,
                path,
                headers=headers,
                params=params,
                timeout=self._json_timeout if timeout is None else timeout,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, OSError) as exc:
            raise AgentUnavailable("agent unavailable") from exc
        if response.status_code >= 400:
            await self._raise_for_status(response)
        try:
            payload: object = response.json()
        except ValueError as exc:
            raise AgentProtocolError("invalid JSON response") from exc
        if not isinstance(payload, dict):
            raise AgentProtocolError("unexpected JSON response")
        return cast("dict[str, object]", payload)

    async def _stream_ndjson(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
    ) -> AsyncIterator[dict[str, object]]:
        headers = self._auth_headers()
        try:
            async with self._client.stream(
                method,
                path,
                headers=headers,
                params=params,
                timeout=self._stream_timeout,
            ) as response:
                if response.status_code >= 400:
                    await self._raise_for_status(response)
                async for raw_line in response.aiter_lines():
                    line = raw_line.strip()
                    if not line:
                        continue
                    yield _decode_json_object(line)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, OSError) as exc:
            raise AgentUnavailable("agent unavailable") from exc

    async def health(self) -> bool:
        """Return ``True`` only when ``GET /v1/health`` succeeds.

        Any error (auth, protocol, transport) yields ``False`` so the public
        ``/api/health`` route can always answer without raising.
        """
        try:
            await self._request_json("GET", "/v1/health")
        except Exception:
            return False
        return True

    async def system(self) -> dict[str, object]:
        """Return the agent host information (``GET /v1/system``)."""
        return await self._request_json("GET", "/v1/system")

    async def list_projects(self) -> list[dict[str, object]]:
        """Return the cached project list (``GET /v1/projects``)."""
        payload = await self._request_json("GET", "/v1/projects")
        projects = payload.get("projects")
        if not isinstance(projects, list):
            raise AgentProtocolError("missing projects list")
        result: list[dict[str, object]] = []
        for item in projects:
            if not isinstance(item, dict):
                raise AgentProtocolError("invalid project entry")
            result.append(cast("dict[str, object]", item))
        return result

    async def get_project(self, name: str) -> dict[str, object]:
        """Return one project (``GET /v1/projects/{name}``)."""
        return await self._request_json("GET", _project_path(name))

    async def rescan(self) -> dict[str, object]:
        """Trigger a registry refresh (``POST /v1/rescan``)."""
        return await self._request_json(
            "POST",
            "/v1/rescan",
            timeout=httpx.Timeout(_RESCAN_TIMEOUT_SECONDS, connect=_CONNECT_TIMEOUT_SECONDS),
        )

    def stream_events(self) -> AsyncIterator[dict[str, object]]:
        """Yield the agent event stream (``GET /v1/events``, NDJSON)."""
        return self._stream_ndjson("GET", "/v1/events")

    def stream_action(self, name: str, action: str) -> AsyncIterator[dict[str, object]]:
        """Yield one project action (``POST /v1/projects/{name}/{action}``).

        ``action`` is restricted to ``start``, ``stop`` and ``restart``; any
        other value raises :class:`ValueError` before a request is built.
        """
        if action not in _ACTIONS:
            raise ValueError(f"unsupported action {action!r}")
        return self._stream_ndjson("POST", f"{_project_path(name)}/{action}")

    def stream_logs(
        self,
        name: str,
        service: str,
        tail: int,
    ) -> AsyncIterator[dict[str, object]]:
        """Yield followed logs (``GET /v1/projects/{name}/logs``, NDJSON).

        Query values are passed through ``httpx`` so they are encoded
        correctly; the client never concatenates them into a raw URL.
        """
        return self._stream_ndjson(
            "GET",
            f"{_project_path(name)}/logs",
            params={"service": service, "tail": tail},
        )
