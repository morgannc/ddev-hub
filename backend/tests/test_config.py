"""Unit tests for hub_web.config (no Docker, no ddev, no database)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from hub_web.config import Settings, get_settings, parse_duration


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop HUB_* variables injected by DDEV so defaults are testable."""
    for key in list(os.environ):
        if key.startswith("HUB_"):
            monkeypatch.delenv(key, raising=False)


def test_defaults() -> None:
    settings = Settings()

    assert settings.database_url == "sqlite:////var/www/html/data/hub.db"
    assert settings.agent_socket == Path("/run/hub/agent.sock")
    assert settings.agent_token_file == Path("/run/hub/token")
    assert settings.agent_timeout_seconds == 30.0
    assert settings.session_ttl_seconds == 12 * 60 * 60
    assert settings.session_max_age_seconds == 7 * 24 * 60 * 60
    assert settings.job_concurrency == 2
    assert settings.cookie_secure is None
    assert settings.log_level == "INFO"
    assert settings.allowed_ips == ""
    assert settings.ip_filter_enabled is False
    assert settings.public_url == "https://ddev-hub.ddev.site"
    assert settings.default_language == "en"
    assert settings.data_dir == Path("/var/www/html/data")
    assert settings.jobs_dir == Path("/var/www/html/data/jobs")


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUB_DATABASE_URL", "sqlite:////tmp/hub-test/hub.db")
    monkeypatch.setenv("HUB_AGENT_SOCKET", "/tmp/agent.sock")
    monkeypatch.setenv("HUB_AGENT_TOKEN_FILE", "/tmp/token")
    monkeypatch.setenv("HUB_AGENT_TIMEOUT_SECONDS", "2.5")
    monkeypatch.setenv("HUB_SESSION_TTL", "7d")
    monkeypatch.setenv("HUB_SESSION_MAX_AGE", "24h")
    monkeypatch.setenv("HUB_JOB_CONCURRENCY", "4")
    monkeypatch.setenv("HUB_COOKIE_SECURE", "true")
    monkeypatch.setenv("HUB_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("HUB_ALLOWED_IPS", "192.168.1.0/24, 203.0.113.10")
    monkeypatch.setenv("HUB_PUBLIC_URL", "https://hub.example.com")
    monkeypatch.setenv("HUB_DEFAULT_LANGUAGE", "FR")

    settings = Settings()

    assert settings.database_url == "sqlite:////tmp/hub-test/hub.db"
    assert settings.agent_socket == Path("/tmp/agent.sock")
    assert settings.agent_token_file == Path("/tmp/token")
    assert settings.agent_timeout_seconds == 2.5
    assert settings.session_ttl_seconds == 7 * 24 * 60 * 60
    assert settings.session_max_age_seconds == 24 * 60 * 60
    assert settings.job_concurrency == 4
    assert settings.cookie_secure is True
    assert settings.log_level == "DEBUG"
    assert settings.allowed_ips == "192.168.1.0/24, 203.0.113.10"
    assert settings.ip_filter_enabled is True
    assert settings.public_url == "https://hub.example.com"
    assert settings.default_language == "fr"
    assert settings.data_dir == Path("/tmp/hub-test")
    assert settings.jobs_dir == Path("/tmp/hub-test/jobs")


@pytest.mark.parametrize("value", [0, 9])
def test_job_concurrency_is_bounded(monkeypatch: pytest.MonkeyPatch, value: int) -> None:
    monkeypatch.setenv("HUB_JOB_CONCURRENCY", str(value))

    with pytest.raises(ValidationError):
        Settings()


def test_cookie_secure_can_be_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUB_COOKIE_SECURE", "false")

    assert Settings().cookie_secure is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1", True),
        ("true", True),
        ("TRUE", True),
        ("0", False),
        ("false", False),
        ("FALSE", False),
    ],
)
def test_cookie_secure_parses_explicit_values(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: bool
) -> None:
    monkeypatch.setenv("HUB_COOKIE_SECURE", raw)

    assert Settings().cookie_secure is expected


def test_ip_filter_is_disabled_for_blank_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUB_ALLOWED_IPS", "   ")

    assert Settings().ip_filter_enabled is False


@pytest.mark.parametrize(
    ("allowed_ips", "public_url", "expected"),
    [
        ("", "https://hub.example.com", True),
        ("", "http://192.0.2.10:8080", True),
        ("", "HTTPS://HUB.EXAMPLE.COM/path", True),
        ("", "https://localhost", False),
        ("", "http://127.0.0.1:8088", False),
        ("", "http://[::1]:8088", False),
        ("", "https://ddev-hub.ddev.site", False),
        ("", "https://my-hub.ddev.site:8443", False),
        ("192.168.1.0/24", "https://hub.example.com", False),
        ("", "not a url", False),
        ("", "https://hub.example.com:not-a-port", False),
        ("", "", False),
    ],
)
def test_exposure_warning(allowed_ips: str, public_url: str, expected: bool) -> None:
    settings = Settings(allowed_ips=allowed_ips, public_url=public_url)

    assert settings.exposure_warning is expected


@pytest.mark.parametrize("value", ["de", "", "english"])
def test_default_language_rejects_unsupported_value(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("HUB_DEFAULT_LANGUAGE", value)

    with pytest.raises(ValidationError, match="HUB_DEFAULT_LANGUAGE"):
        Settings()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("30m", 30 * 60),
        ("12h", 12 * 60 * 60),
        ("7d", 7 * 24 * 60 * 60),
        ("45s", 45),
        ("90", 90),
        ("  2h ", 2 * 60 * 60),
    ],
)
def test_session_ttl_parsing(monkeypatch: pytest.MonkeyPatch, raw: str, expected: int) -> None:
    monkeypatch.setenv("HUB_SESSION_TTL", raw)

    assert Settings().session_ttl_seconds == expected


def test_session_ttl_accepts_field_name() -> None:
    settings = Settings.model_validate({"session_ttl_seconds": "2h"})
    assert settings.session_ttl_seconds == 2 * 60 * 60


@pytest.mark.parametrize("raw", ["fortnight", "12x", "0", "-5"])
def test_session_ttl_invalid_value_raises_clear_error(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("HUB_SESSION_TTL", raw)

    with pytest.raises(ValidationError, match="HUB_SESSION_TTL"):
        Settings()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("7d", 7 * 24 * 60 * 60),
        ("24h", 24 * 60 * 60),
        ("90", 90),
    ],
)
def test_session_max_age_parsing(monkeypatch: pytest.MonkeyPatch, raw: str, expected: int) -> None:
    monkeypatch.setenv("HUB_SESSION_MAX_AGE", raw)

    assert Settings().session_max_age_seconds == expected


def test_session_max_age_accepts_field_name() -> None:
    settings = Settings.model_validate({"session_max_age_seconds": "24h"})
    assert settings.session_max_age_seconds == 24 * 60 * 60


@pytest.mark.parametrize("raw", ["0", "-5", "fortnight", "12x"])
def test_session_max_age_invalid_value_raises_clear_error(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("HUB_SESSION_MAX_AGE", raw)

    with pytest.raises(ValidationError, match="HUB_SESSION_MAX_AGE"):
        Settings()


def test_parse_duration_rejects_non_string_non_int() -> None:
    with pytest.raises(ValueError, match="HUB_SESSION_TTL"):
        parse_duration(1.5)


def test_data_dir_falls_back_for_in_memory_database() -> None:
    settings = Settings(database_url="sqlite:///:memory:")

    assert settings.data_dir == Path("/var/www/html/data")


def test_get_settings_is_cached() -> None:
    get_settings.cache_clear()
    try:
        assert get_settings() is get_settings()
    finally:
        get_settings.cache_clear()
