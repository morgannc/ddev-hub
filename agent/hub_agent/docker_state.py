"""Docker container correlation and project status (SPECS §5.4.2-5.4.3).

The module is read-only: it lists containers carrying the
``com.ddev.platform=ddev`` label, joins them to the registry through
``com.ddev.site-name`` and derives a :class:`ProjectState` per project. No
container is ever started, stopped or inspected further.

Docker is imported lazily so unit tests never load the SDK: inject a
:class:`ContainerLister` fake through :class:`DockerState` instead.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Protocol

from hub_agent.config import AgentSettings
from hub_agent.models import ProjectState, ProjectStatus, ServiceState
from hub_agent.registry import RegistryEntry

logger = logging.getLogger("hub_agent.docker_state")

LABEL_PLATFORM = "com.ddev.platform"
LABEL_SITE_NAME = "com.ddev.site-name"
LABEL_APPROOT = "com.ddev.approot"
LABEL_COMPOSE_SERVICE = "com.docker.compose.service"
DDEV_PLATFORM_FILTER = f"{LABEL_PLATFORM}=ddev"

_ACTIVE_OVERRIDES: frozenset[str] = frozenset({"starting", "stopping"})


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _as_optional_str(value: object) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _as_mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _as_labels(value: object) -> Mapping[str, str]:
    labels = {
        key: item
        for key, item in _as_mapping(value).items()
        if isinstance(key, str) and isinstance(item, str)
    }
    return MappingProxyType(labels)


def _health_from(block: object) -> str | None:
    if isinstance(block, str):
        return _as_optional_str(block)
    return _as_optional_str(_as_mapping(block).get("Status"))


@dataclass(frozen=True, slots=True)
class ContainerSnapshot:
    """The subset of a Docker container the agent needs for correlation."""

    id: str
    name: str
    site_name: str | None = None
    approot: str | None = None
    service: str | None = None
    state: str = ""
    health: str | None = None
    labels: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    @classmethod
    def from_sdk(cls, container: object) -> ContainerSnapshot:
        """Build a snapshot from a Docker SDK container, tolerating gaps."""
        labels = _as_labels(getattr(container, "labels", None))
        state_block = _as_mapping(_as_mapping(getattr(container, "attrs", None)).get("State"))
        return cls(
            id=_as_str(getattr(container, "id", None)),
            name=_as_str(getattr(container, "name", None)),
            site_name=labels.get(LABEL_SITE_NAME),
            approot=labels.get(LABEL_APPROOT),
            service=labels.get(LABEL_COMPOSE_SERVICE),
            state=_as_str(state_block.get("Status")),
            health=_health_from(state_block.get("Health")),
            labels=labels,
        )

    @classmethod
    def from_mapping(cls, data: Mapping[str, object]) -> ContainerSnapshot:
        """Build a snapshot from a Docker-like mapping (tests and fixtures)."""
        labels = _as_labels(data.get("Labels"))
        raw_state = data.get("State")
        state_block = _as_mapping(raw_state)
        health = _health_from(state_block.get("Health"))
        if health is None:
            health = _health_from(data.get("Health"))
        return cls(
            id=_as_str(data.get("Id")),
            name=_as_str(data.get("Name")),
            site_name=labels.get(LABEL_SITE_NAME),
            approot=labels.get(LABEL_APPROOT),
            service=labels.get(LABEL_COMPOSE_SERVICE),
            state=_as_str(raw_state) or _as_str(state_block.get("Status")),
            health=health,
            labels=labels,
        )


class ContainerLister(Protocol):
    """Read-only source of DDEV container snapshots."""

    def list_containers(self) -> list[ContainerSnapshot]: ...


class DockerSdkLister:
    """List DDEV containers through the Docker SDK (read-only)."""

    def list_containers(self) -> list[ContainerSnapshot]:
        try:
            import docker
        except Exception as exc:
            logger.warning("docker SDK unavailable (%s)", type(exc).__name__)
            return []

        try:
            client = docker.from_env()
        except Exception as exc:
            logger.warning("docker client unavailable (%s)", type(exc).__name__)
            return []

        try:
            containers = client.containers.list(
                all=True,
                filters={"label": DDEV_PLATFORM_FILTER},
            )
            return [ContainerSnapshot.from_sdk(container) for container in containers]
        except Exception as exc:
            logger.warning("docker container listing failed (%s)", type(exc).__name__)
            return []
        finally:
            with suppress(Exception):
                client.close()


class DockerState:
    """Correlate registry entries with DDEV containers and compute status."""

    def __init__(self, settings: AgentSettings, lister: ContainerLister | None = None) -> None:
        self._settings = settings
        self._lister: ContainerLister = DockerSdkLister() if lister is None else lister

    async def collect(
        self,
        registry: Mapping[str, RegistryEntry],
        overrides: Mapping[str, ProjectStatus] | None = None,
    ) -> dict[str, ProjectState]:
        """Return one :class:`ProjectState` per registry entry; never raises."""
        try:
            containers = await asyncio.to_thread(self._lister.list_containers)
        except Exception as exc:
            logger.warning("docker container listing failed (%s)", type(exc).__name__)
            containers = []

        by_site: dict[str, list[ContainerSnapshot]] = {}
        for container in containers:
            if container.site_name:
                by_site.setdefault(container.site_name, []).append(container)

        active_overrides: Mapping[str, ProjectStatus] = {} if overrides is None else overrides
        last_seen = datetime.now(UTC).isoformat()
        states: dict[str, ProjectState] = {}
        for name, entry in registry.items():
            try:
                states[name] = self._project_state(
                    name,
                    entry,
                    by_site.get(name, []),
                    active_overrides,
                    last_seen,
                )
            except Exception as exc:
                logger.warning("project state failed (%s)", type(exc).__name__)
                states[name] = ProjectState(
                    name=name,
                    approot=str(entry.approot) if entry.approot is not None else "",
                    status="missing",
                    self=name == self._settings.site_name,
                    outside_root=entry.outside_root,
                    type=entry.type or "",
                    last_seen=last_seen,
                )
        return states

    def _project_state(
        self,
        name: str,
        entry: RegistryEntry,
        containers: list[ContainerSnapshot],
        overrides: Mapping[str, ProjectStatus],
        last_seen: str,
    ) -> ProjectState:
        status = self._compute_status(entry, containers, overrides.get(name))
        return ProjectState(
            name=name,
            approot=str(entry.approot) if entry.approot is not None else "",
            status=status,
            self=name == self._settings.site_name,
            outside_root=entry.outside_root,
            type=entry.type or "",
            services=self._services(containers),
            last_seen=last_seen,
        )

    def _compute_status(
        self,
        entry: RegistryEntry,
        containers: list[ContainerSnapshot],
        override: ProjectStatus | None,
    ) -> ProjectStatus:
        if not self._approot_exists(entry.approot):
            return "missing"
        if override is not None and override in _ACTIVE_OVERRIDES:
            return override
        if not containers:
            return "stopped"
        running = [container.state.lower() == "running" for container in containers]
        unhealthy = any((container.health or "").lower() == "unhealthy" for container in containers)
        if all(running) and not unhealthy:
            return "running"
        if not any(running):
            return "stopped"
        return "degraded"

    @staticmethod
    def _approot_exists(approot: Path | None) -> bool:
        if approot is None:
            return False
        try:
            return approot.exists()
        except OSError:
            return False

    @staticmethod
    def _services(containers: list[ContainerSnapshot]) -> list[ServiceState]:
        ordered = sorted(containers, key=lambda c: (c.service or "", c.name))
        return [
            ServiceState(
                name=container.name,
                service=container.service,
                status=container.state,
                health=container.health,
                ports=[],
            )
            for container in ordered
        ]
