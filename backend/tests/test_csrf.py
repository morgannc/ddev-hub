"""CSRF double-submit and authentication cookie tests."""

from __future__ import annotations

import pytest
from starlette.requests import Request
from starlette.responses import Response

from hub_web.auth import (
    CSRF_COOKIE,
    CSRF_HEADER,
    SESSION_COOKIE,
    clear_auth_cookies,
    csrf_matches,
    generate_csrf_token,
    require_csrf,
    set_auth_cookies,
)
from hub_web.errors import ApiError


def _request(
    method: str,
    *,
    cookie: str | None = None,
    header: str | None = None,
) -> Request:
    headers: list[tuple[bytes, bytes]] = []
    if cookie is not None:
        headers.append((b"cookie", f"{CSRF_COOKIE}={cookie}".encode()))
    if header is not None:
        headers.append((CSRF_HEADER.lower().encode(), header.encode()))
    return Request({"type": "http", "method": method, "path": "/", "headers": headers})


def test_constants() -> None:
    assert SESSION_COOKIE == "hub_session"
    assert CSRF_COOKIE == "hub_csrf"
    assert CSRF_HEADER == "X-CSRF-Token"


def test_generate_csrf_token_is_unique_and_long() -> None:
    first = generate_csrf_token()
    second = generate_csrf_token()

    assert first != second
    assert len(first) >= 40


def test_csrf_matches() -> None:
    assert csrf_matches("abc", "abc") is True
    assert csrf_matches("abc", "abd") is False
    assert csrf_matches(None, "abc") is False
    assert csrf_matches("abc", None) is False
    assert csrf_matches("", "") is False


def test_require_csrf_accepts_matching_cookie_and_header() -> None:
    require_csrf(_request("POST", cookie="token", header="token"))
    require_csrf(_request("DELETE", cookie="token", header="token"))


def test_require_csrf_rejects_missing_or_mismatched() -> None:
    for request in (
        _request("POST"),
        _request("POST", cookie="token"),
        _request("POST", header="token"),
        _request("POST", cookie="token", header="other"),
    ):
        with pytest.raises(ApiError) as error:
            require_csrf(request)
        assert error.value.status_code == 403
        assert error.value.code == "web.csrf_invalid"


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
def test_require_csrf_ignores_safe_methods(method: str) -> None:
    require_csrf(_request(method))


def test_set_auth_cookies_attributes() -> None:
    response = Response()
    set_auth_cookies(response, "session-token", "csrf-token", secure=True, ttl_seconds=3600)

    cookies = response.headers.getlist("set-cookie")
    assert len(cookies) == 2
    session_cookie = next(c for c in cookies if c.startswith(f"{SESSION_COOKIE}="))
    csrf_cookie = next(c for c in cookies if c.startswith(f"{CSRF_COOKIE}="))

    lowered = session_cookie.lower()
    assert "httponly" in lowered
    assert "samesite=strict" in lowered
    assert "secure" in lowered
    assert "path=/" in lowered
    assert "max-age=3600" in lowered

    csrf_lowered = csrf_cookie.lower()
    assert "httponly" not in csrf_lowered
    assert "samesite=strict" in csrf_lowered
    assert "secure" in csrf_lowered
    assert "path=/" in csrf_lowered


def test_set_auth_cookies_without_secure() -> None:
    response = Response()
    set_auth_cookies(response, "session-token", "csrf-token", secure=False, ttl_seconds=60)

    for cookie in response.headers.getlist("set-cookie"):
        assert "secure" not in cookie.lower()


def test_clear_auth_cookies_expires_both() -> None:
    response = Response()
    clear_auth_cookies(response)

    cookies = response.headers.getlist("set-cookie")
    assert len(cookies) == 2
    for cookie in cookies:
        assert "max-age=0" in cookie.lower()
