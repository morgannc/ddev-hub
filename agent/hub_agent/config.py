"""Agent runtime settings (SPECS §5).

All environment access happens in :meth:`AgentSettings.from_env`; importing
this module never reads the process environment or touches the host. The
dataclass is frozen so a running application keeps a stable snapshot.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TOKEN_FILE = Path("/run/hub/token")
DEFAULT_SOCKET_PATH = Path("/run/hub/agent.sock")
DEFAULT_PROJECTS_ROOT = Path("/home")
DEFAULT_SITE_NAME = "ddev-hub"
DEFAULT_APPROOT = Path("/var/www/html")
DEFAULT_HOST_PROC = Path("/host/proc")
DEFAULT_HOSTFS = Path("/hostfs")
DEFAULT_HOST_CONFIG_DIR = Path("/mnt/ddev-host-config")
DEFAULT_DISK_MOUNTS = (Path("/"),)
DEFAULT_DDEV_BINARY = "ddev"
REGISTRY_FILENAME = "project_list.yaml"

FALLBACK_HOST_PROC = Path("/proc")
FALLBACK_HOSTFS = Path("/")


def _first_existing(primary: Path, fallback: Path) -> Path:
    """Return ``primary`` when it exists, otherwise ``fallback``."""
    return primary if primary.exists() else fallback


def _parse_disk_mounts(raw: str) -> tuple[Path, ...]:
    mounts = tuple(Path(item.strip()) for item in raw.split(",") if item.strip())
    return mounts or DEFAULT_DISK_MOUNTS


def _parse_allowed_projects(raw: str) -> frozenset[str] | None:
    """Parse the comma-separated allowlist; an empty value means "all"."""
    names = sorted({item.strip() for item in raw.split(",") if item.strip()})
    return frozenset(names) if names else None


def _parse_int(raw: str | None, default: int) -> int:
    """Parse an integer, falling back to ``default`` when invalid."""
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _parse_int_in_range(
    raw: str | None,
    default: int,
    *,
    minimum: int,
    maximum: int | None = None,
) -> int:
    """Parse and clamp an integer to ``minimum``/``maximum``."""
    value = _parse_int(raw, default)
    if value < minimum:
        value = minimum
    if maximum is not None and value > maximum:
        value = maximum
    return value


def _parse_float(raw: str | None, default: float) -> float:
    """Parse a float, falling back to ``default`` when invalid."""
    if raw is None:
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class AgentSettings:
    """Immutable agent configuration resolved once at startup."""

    token_file: Path = DEFAULT_TOKEN_FILE
    socket_path: Path = DEFAULT_SOCKET_PATH
    projects_root: Path = DEFAULT_PROJECTS_ROOT
    site_name: str = DEFAULT_SITE_NAME
    approot: Path = DEFAULT_APPROOT
    host_proc: Path = DEFAULT_HOST_PROC
    hostfs: Path = DEFAULT_HOSTFS
    disk_mounts: tuple[Path, ...] = DEFAULT_DISK_MOUNTS
    allowed_projects: frozenset[str] | None = None
    ddev_binary: str = DEFAULT_DDEV_BINARY
    action_timeout_seconds: float = 600.0
    logs_tail_max: int = 1000
    host_config_dir: Path = DEFAULT_HOST_CONFIG_DIR
    enrich_concurrency: int = 6
    startup_sizes_delay: float = 60.0
    sizes_per_tick: int = 8

    @property
    def registry_file(self) -> Path:
        """Read-only host registry mounted into the agent (SPECS §5.1)."""
        return self.host_config_dir / REGISTRY_FILENAME

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> AgentSettings:
        """Build settings from ``environ`` (defaults to ``os.environ``)."""
        env = os.environ if environ is None else environ
        host_proc = Path(env.get("HUB_HOST_PROC", str(DEFAULT_HOST_PROC)))
        hostfs = Path(env.get("HUB_HOST_ROOT", str(DEFAULT_HOSTFS)))
        return cls(
            token_file=Path(env.get("HUB_AGENT_TOKEN_FILE", str(DEFAULT_TOKEN_FILE))),
            socket_path=Path(env.get("HUB_AGENT_SOCKET", str(DEFAULT_SOCKET_PATH))),
            projects_root=Path(env.get("HUB_PROJECTS_ROOT", str(DEFAULT_PROJECTS_ROOT))),
            site_name=env.get("DDEV_SITENAME", DEFAULT_SITE_NAME),
            approot=Path(env.get("DDEV_APPROOT", str(DEFAULT_APPROOT))),
            host_proc=_first_existing(host_proc, FALLBACK_HOST_PROC),
            hostfs=_first_existing(hostfs, FALLBACK_HOSTFS),
            disk_mounts=_parse_disk_mounts(env.get("HUB_DISK_MOUNTS", "/")),
            allowed_projects=_parse_allowed_projects(env.get("HUB_AGENT_ALLOWED_PROJECTS", "")),
            ddev_binary=env.get("DDEV_BINARY", DEFAULT_DDEV_BINARY),
            host_config_dir=Path(env.get("HUB_HOST_CONFIG_DIR", str(DEFAULT_HOST_CONFIG_DIR))),
            enrich_concurrency=_parse_int_in_range(
                env.get("HUB_ENRICH_CONCURRENCY"),
                6,
                minimum=1,
                maximum=16,
            ),
            startup_sizes_delay=max(
                0.0,
                _parse_float(env.get("HUB_STARTUP_SIZES_DELAY"), 60.0),
            ),
            sizes_per_tick=_parse_int_in_range(
                env.get("HUB_SIZES_PER_TICK"),
                8,
                minimum=1,
            ),
        )
