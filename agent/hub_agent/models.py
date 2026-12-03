"""Pydantic payloads exposed by the agent API (SPECS §5.2, §5.4).

The models are intentionally minimal for the current task. Later tasks fill
the project state from the registry, Docker and ``ddev describe``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ProjectStatus = Literal["running", "stopped", "degraded", "starting", "stopping", "missing"]


class SystemInfo(BaseModel):
    """Host and toolchain information returned by ``GET /v1/system``."""

    ddev_version: str
    docker_version: str
    os: str
    hostname: str
    cpu_count: int
    memory_total_bytes: int
    memory_available_bytes: int
    load_average: list[float]


class ServiceState(BaseModel):
    """One container belonging to a project (SPECS §5.4.2)."""

    name: str
    service: str | None = None
    status: str = ""
    health: str | None = None
    url: str | None = None
    ports: list[str] = Field(default_factory=list)


class ProjectState(BaseModel):
    """Stable skeleton of a project entry; populated by later tasks."""

    name: str = ""
    approot: str = ""
    status: ProjectStatus = "missing"
    self: bool = False
    outside_root: bool = False
    cpu_percent: float = 0.0
    memory_mb: float = 0.0
    disk_bytes: int = 0
    disk_label: str = ""
    type: str = ""
    docroot: str = ""
    cms: str = ""
    cms_version: str = ""
    php_version: str = ""
    webserver: str = ""
    database: str = ""
    branch: str = ""
    last_commit_at: str | None = None
    urls: list[str] = Field(default_factory=list)
    mailpit_url: str | None = None
    services: list[ServiceState] = Field(default_factory=list)
    last_seen: str | None = None


class DiskUsage(BaseModel):
    """Usage of one filesystem exposed in the host metrics snapshot."""

    mount: str
    total_bytes: int
    used_bytes: int
    free_bytes: int
    percent: float


class HostMetrics(BaseModel):
    """Host snapshot published as ``metrics.host`` (SPECS §5.4.5)."""

    cpu_percent: float
    memory_total_bytes: int
    memory_used_bytes: int
    memory_available_bytes: int
    memory_percent: float
    load_average: list[float] = Field(default_factory=list)
    disks: list[DiskUsage] = Field(default_factory=list)
    timestamp: str


class ContainerMetrics(BaseModel):
    """Per-container resource usage read from the Docker API (read-only)."""

    container_id: str
    name: str
    site_name: str | None = None
    service: str | None = None
    cpu_percent: float
    memory_bytes: int
    memory_limit_bytes: int
    memory_percent: float


class ProjectMetrics(BaseModel):
    """Container metrics summed per project (SPECS §5.2, §5.4.5)."""

    cpu_percent: float
    memory_mb: float
    container_count: int


class ErrorBody(BaseModel):
    """Stable error envelope used by the agent's 401/404 responses."""

    code: str
    message: str
    params: dict[str, object] = Field(default_factory=dict)
