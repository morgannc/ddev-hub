"""ASGI security headers and client IP extraction.

The headers middleware is a raw ASGI callable rather than
``BaseHTTPMiddleware``: buffering the response would break the Server-Sent
Events stream served by ``GET /api/events``.

Only ``X-Real-IP`` is trusted for the client address. nginx sets it from the
real client after resolving ``X-Forwarded-For`` on the Docker private ranges;
the web container must never read ``X-Forwarded-For`` itself because an
attacker can send an arbitrary value.
"""

from __future__ import annotations

import ipaddress
from typing import cast

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_HSTS = "max-age=31536000; includeSubDomains"
_STATIC_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
    (b"x-frame-options", b"DENY"),
)
_API_CSP = b"default-src 'none'; frame-ancestors 'none'"


def _header_value(scope: Scope, name: bytes) -> str:
    """Return the first value of ``name`` from the raw request headers."""
    raw_headers = cast("list[tuple[bytes, bytes]]", scope.get("headers", []))
    for key, value in raw_headers:
        if key == name:
            return value.decode("latin-1")
    return ""


def _is_https(scope: Scope) -> bool:
    """Whether the request reached the API over HTTPS."""
    if scope.get("scheme") == "https":
        return True
    return _header_value(scope, b"x-forwarded-proto").split(",", 1)[0].strip().lower() == "https"


class SecurityHeadersMiddleware:
    """Add the security headers without touching existing ones.

    ``http.response.start`` headers are inspected in place: a header already
    set by the application (for example ``Content-Type`` or ``Cache-Control``
    on an SSE response) is never overwritten.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        is_https = _is_https(scope)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {key.lower() for key, _value in headers}
                for name, value in _STATIC_HEADERS:
                    if name not in present:
                        headers.append((name, value))
                        present.add(name)
                if path.startswith("/api") and b"content-security-policy" not in present:
                    headers.append((b"content-security-policy", _API_CSP))
                    present.add(b"content-security-policy")
                if is_https and b"strict-transport-security" not in present:
                    headers.append((b"strict-transport-security", _HSTS.encode("ascii")))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def get_client_ip(request: Request) -> str:
    """Return the validated client IP, falling back to the socket peer.

    ``X-Real-IP`` may contain a comma-separated list (the first element is the
    client). An absent or invalid value falls back to ``request.client.host``.
    ``X-Forwarded-For`` is deliberately ignored.
    """
    raw = request.headers.get("x-real-ip", "")
    candidate = raw.split(",", 1)[0].strip()
    if candidate:
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            pass
    client = request.client
    return client.host if client is not None else ""
