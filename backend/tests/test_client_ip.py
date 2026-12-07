"""Tests for ``get_client_ip`` (SPECS §7.4).

``X-Real-IP`` is the only trusted source; ``X-Forwarded-For`` is ignored.
"""

from __future__ import annotations

from collections.abc import Mapping

from starlette.requests import Request

from hub_web.middleware import get_client_ip


def _request(
    headers: Mapping[str, str] | None = None,
    client: tuple[str, int] | None = ("10.0.0.5", 54321),
) -> Request:
    raw_headers = [
        (name.lower().encode("latin-1"), value.encode("latin-1"))
        for name, value in (headers or {}).items()
    ]
    scope: dict[str, object] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "root_path": "",
        "headers": raw_headers,
        "client": client,
        "server": ("testserver", 80),
    }
    return Request(scope)


def test_valid_x_real_ip_is_returned() -> None:
    assert get_client_ip(_request({"X-Real-IP": "203.0.113.7"})) == "203.0.113.7"


def test_ipv6_x_real_ip_is_normalised() -> None:
    assert get_client_ip(_request({"X-Real-IP": "2001:0db8::1"})) == "2001:db8::1"


def test_first_element_of_a_list_is_used() -> None:
    request = _request({"X-Real-IP": "203.0.113.7, 10.0.0.1"})

    assert get_client_ip(request) == "203.0.113.7"


def test_invalid_x_real_ip_falls_back_to_the_peer() -> None:
    assert get_client_ip(_request({"X-Real-IP": "not-an-ip"})) == "10.0.0.5"


def test_absent_x_real_ip_falls_back_to_the_peer() -> None:
    assert get_client_ip(_request()) == "10.0.0.5"


def test_missing_peer_returns_an_empty_string() -> None:
    assert get_client_ip(_request(client=None)) == ""


def test_x_forwarded_for_is_never_trusted() -> None:
    request = _request({"X-Forwarded-For": "198.51.100.9"})

    assert get_client_ip(request) == "10.0.0.5"
