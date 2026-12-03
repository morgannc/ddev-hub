"""Application settings for the DDEV Hub web API.

Settings are read from ``HUB_*`` environment variables with
``pydantic-settings``. Importing this module never opens a database
connection; the SQLite file is only touched by Alembic or by the ORM when a
session is actually used.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_DATABASE_URL = "sqlite:////var/www/html/data/hub.db"
_DEFAULT_DATA_DIR = Path("/var/www/html/data")

_DURATION_RE = re.compile(r"^\s*(\d+)\s*([smhd])?\s*$", re.IGNORECASE)
_DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(value: object) -> int:
    """Convert ``30m`` / ``12h`` / ``7d`` (or a plain number) to seconds."""
    if isinstance(value, bool):
        raise ValueError(f"invalid HUB_SESSION_TTL {value!r}: expected <int><s|m|h|d>")
    if isinstance(value, int):
        seconds = value
    elif isinstance(value, str):
        match = _DURATION_RE.match(value)
        if match is None:
            raise ValueError(
                f"invalid HUB_SESSION_TTL {value!r}: expected <int><s|m|h|d>, "
                "for example 30m, 12h or 7d"
            )
        seconds = int(match.group(1)) * _DURATION_UNITS[(match.group(2) or "s").lower()]
    else:
        raise ValueError(f"invalid HUB_SESSION_TTL {value!r}: expected <int><s|m|h|d>")
    if seconds <= 0:
        raise ValueError(f"invalid HUB_SESSION_TTL {value!r}: must be greater than zero")
    return seconds


class Settings(BaseSettings):
    """Runtime configuration for the web container."""

    model_config = SettingsConfigDict(
        env_prefix="HUB_",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
    )

    database_url: str = _DEFAULT_DATABASE_URL
    agent_socket: Path = Path("/run/hub/agent.sock")
    agent_token_file: Path = Path("/run/hub/token")
    agent_timeout_seconds: float = 30.0
    session_ttl_seconds: int = Field(default=43200, validation_alias="HUB_SESSION_TTL")
    job_concurrency: int = Field(default=2, ge=1, le=8)
    cookie_secure: bool | None = None
    log_level: str = "INFO"
    allowed_ips: str = ""
    public_url: str = "https://ddev-hub.ddev.site"
    default_language: str = "en"

    @field_validator("session_ttl_seconds", mode="before")
    @classmethod
    def _validate_session_ttl(cls, value: object) -> int:
        return parse_duration(value)

    @field_validator("default_language", mode="before")
    @classmethod
    def _validate_default_language(cls, value: object) -> str:
        language = str(value).strip().lower()
        if language not in {"en", "fr"}:
            raise ValueError("HUB_DEFAULT_LANGUAGE must be 'en' or 'fr'")
        return language

    @property
    def data_dir(self) -> Path:
        """Directory holding the SQLite database and job logs."""
        prefix = "sqlite:///"
        if self.database_url.startswith(prefix):
            raw_path = self.database_url[len(prefix) :]
            if raw_path and raw_path != ":memory:":
                return Path(raw_path).expanduser().parent
        return _DEFAULT_DATA_DIR

    @property
    def ip_filter_enabled(self) -> bool:
        """Whether nginx was given at least one allowed IP or CIDR."""
        return bool(self.allowed_ips.strip())

    @property
    def jobs_dir(self) -> Path:
        """Directory holding the per-job log files (``data/jobs``)."""
        return self.data_dir / "jobs"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings instance (cached)."""
    return Settings()
