"""Host and container metrics aggregation (SPECS §5.4.5).

Everything here is read-only: host figures come from ``psutil`` (with
``PROCFS_PATH`` pointed at the host ``/proc``) and ``shutil.disk_usage``,
container figures from the Docker API ``stats`` endpoint. No container is
started, stopped or modified and no shell command is ever executed.

``psutil`` and ``docker`` are imported lazily so importing this module never
loads them; unit tests inject fakes instead of touching a real daemon.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import shutil
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from hub_agent.config import AgentSettings
from hub_agent.docker_state import (
    DDEV_PLATFORM_FILTER,
    LABEL_COMPOSE_SERVICE,
    LABEL_SITE_NAME,
)
from hub_agent.models import ContainerMetrics, DiskUsage, HostMetrics, ProjectMetrics
from hub_agent.registry import RegistryEntry

logger = logging.getLogger("hub_agent.metrics")

MEGABYTE = 1024 * 1024


def _as_mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _as_number(value: object) -> float | None:
    """Return ``value`` as a finite float unless it is bool or non-numeric."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _as_int(value: object) -> int | None:
    number = _as_number(value)
    return None if number is None else int(number)


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(value, upper))


def _online_cpus(cpu_stats: Mapping[str, object], usage: Mapping[str, object]) -> int | None:
    declared = _as_int(cpu_stats.get("online_cpus"))
    if declared is not None and declared > 0:
        return declared
    percpu = usage.get("percpu_usage")
    if isinstance(percpu, (list, tuple)) and percpu:
        return len(percpu)
    return None


def compute_cpu_percent(stats: Mapping[str, object]) -> float:
    """Compute a container CPU percentage from a Docker ``stats`` payload.

    Uses the Docker formula ``(cpu_delta / system_delta) * online_cpus * 100``
    and returns ``0.0`` whenever the payload is missing or inconsistent. The
    result is bounded to ``[0, 100 * online_cpus]`` (or ``[0, 100]`` when the
    CPU count is unknown).
    """
    try:
        cpu_stats = _as_mapping(stats.get("cpu_stats"))
        precpu_stats = _as_mapping(stats.get("precpu_stats"))
        usage = _as_mapping(cpu_stats.get("cpu_usage"))
        precpu_usage = _as_mapping(precpu_stats.get("cpu_usage"))

        total = _as_number(usage.get("total_usage"))
        previous_total = _as_number(precpu_usage.get("total_usage"))
        system = _as_number(cpu_stats.get("system_cpu_usage"))
        previous_system = _as_number(precpu_stats.get("system_cpu_usage"))
        if total is None or previous_total is None:
            return 0.0
        if system is None or previous_system is None:
            return 0.0

        cpu_delta = total - previous_total
        system_delta = system - previous_system
        if cpu_delta <= 0 or system_delta <= 0:
            return 0.0

        online = _online_cpus(cpu_stats, usage)
        multiplier = float(online) if online is not None else 1.0
        percent = (cpu_delta / system_delta) * multiplier * 100.0
        if not math.isfinite(percent):
            return 0.0
        ceiling = 100.0 * multiplier if online is not None else 100.0
        return _clamp(percent, 0.0, ceiling)
    except Exception:
        return 0.0


def parse_container_stats(
    stats: Mapping[str, object],
    *,
    container_id: str,
    name: str,
    site_name: str | None,
    service: str | None,
) -> ContainerMetrics:
    """Turn one Docker ``stats`` payload into :class:`ContainerMetrics`."""
    memory_stats = _as_mapping(stats.get("memory_stats"))
    usage = _as_number(memory_stats.get("usage"))
    limit = _as_number(memory_stats.get("limit"))
    memory_detail = _as_mapping(memory_stats.get("stats"))

    reusable = _as_number(memory_detail.get("inactive_file"))
    if reusable is None:
        reusable = _as_number(memory_detail.get("cache"))
    if reusable is None:
        reusable = 0.0

    used = max(0.0, (usage if usage is not None else 0.0) - max(0.0, reusable))
    limit_bytes = max(0.0, limit if limit is not None else 0.0)
    memory_percent = 0.0
    if limit_bytes > 0:
        memory_percent = _clamp(used / limit_bytes * 100.0, 0.0, 100.0)

    return ContainerMetrics(
        container_id=container_id,
        name=name,
        site_name=site_name,
        service=service,
        cpu_percent=compute_cpu_percent(stats),
        memory_bytes=int(used),
        memory_limit_bytes=int(limit_bytes),
        memory_percent=memory_percent,
    )


class ContainerMetricsCollector(Protocol):
    """Read-only source of per-container metrics."""

    def collect(self) -> list[ContainerMetrics]: ...


def _labels(value: object) -> Mapping[str, str]:
    return {
        key: item
        for key, item in _as_mapping(value).items()
        if isinstance(key, str) and isinstance(item, str)
    }


class DockerSdkMetricsCollector:
    """Read one-shot stats for running DDEV containers through the Docker SDK."""

    def __init__(self, max_concurrency: int = 6) -> None:
        self._max_concurrency = max(1, max_concurrency)

    def collect(self) -> list[ContainerMetrics]:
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
            try:
                containers = client.containers.list(
                    all=False,
                    filters={"label": DDEV_PLATFORM_FILTER},
                )
            except Exception as exc:
                logger.warning("docker metrics listing failed (%s)", type(exc).__name__)
                return []

            collected: list[ContainerMetrics] = []
            with ThreadPoolExecutor(max_workers=self._max_concurrency) as executor:
                for metrics in executor.map(self._collect_one, containers):
                    if metrics is not None:
                        collected.append(metrics)
            return collected
        finally:
            with suppress(Exception):
                client.close()

    @staticmethod
    def _collect_one(container: Any) -> ContainerMetrics | None:
        try:
            labels = _labels(getattr(container, "labels", None))
            stats = _as_mapping(container.stats(stream=False))
            return parse_container_stats(
                stats,
                container_id=str(getattr(container, "id", "") or ""),
                name=str(getattr(container, "name", "") or ""),
                site_name=labels.get(LABEL_SITE_NAME),
                service=labels.get(LABEL_COMPOSE_SERVICE),
            )
        except Exception as exc:
            logger.warning("container metrics failed (%s)", type(exc).__name__)
            return None


def aggregate_project_metrics(
    metrics: Iterable[ContainerMetrics],
    registry: Mapping[str, RegistryEntry],
) -> dict[str, ProjectMetrics]:
    """Sum container metrics per registry project; unknown sites are dropped."""
    cumulative: dict[str, tuple[float, int, int]] = {}
    for item in metrics:
        site = item.site_name
        if site is None or site not in registry:
            continue
        cpu = max(0.0, float(item.cpu_percent))
        memory = max(0, int(item.memory_bytes))
        previous_cpu, previous_memory, previous_count = cumulative.get(site, (0.0, 0, 0))
        cumulative[site] = (previous_cpu + cpu, previous_memory + memory, previous_count + 1)

    return {
        site: ProjectMetrics(
            cpu_percent=round(cpu, 2),
            memory_mb=round(memory / MEGABYTE, 2),
            container_count=count,
        )
        for site, (cpu, memory, count) in cumulative.items()
    }


def neutral_host_metrics() -> HostMetrics:
    """Neutral snapshot used whenever the host probe cannot answer."""
    return HostMetrics(
        cpu_percent=0.0,
        memory_total_bytes=0,
        memory_used_bytes=0,
        memory_available_bytes=0,
        memory_percent=0.0,
        load_average=[],
        disks=[],
        timestamp=datetime.now(UTC).isoformat(),
    )


class HostMetricsProbe:
    """Best-effort host probe: reads ``/host/proc`` and configured filesystems."""

    def __init__(self, settings: AgentSettings) -> None:
        self._settings = settings

    def collect(self) -> HostMetrics:
        try:
            import psutil
        except Exception as exc:
            logger.warning("psutil unavailable (%s)", type(exc).__name__)
            return neutral_host_metrics()

        try:
            return self._collect(psutil)
        except Exception as exc:
            logger.warning("host metrics probe failed (%s)", type(exc).__name__)
            return neutral_host_metrics()

    def _collect(self, psutil: Any) -> HostMetrics:
        procfs = self._settings.host_proc
        with suppress(Exception):
            if procfs.is_dir():
                psutil.PROCFS_PATH = str(procfs)

        cpu_percent = self._cpu_percent(psutil)
        (
            memory_total,
            memory_used,
            memory_available,
            memory_percent,
        ) = self._memory(psutil)
        return HostMetrics(
            cpu_percent=cpu_percent,
            memory_total_bytes=memory_total,
            memory_used_bytes=memory_used,
            memory_available_bytes=memory_available,
            memory_percent=memory_percent,
            load_average=self._load_average(psutil),
            disks=self._disks(),
            timestamp=datetime.now(UTC).isoformat(),
        )

    @staticmethod
    def _cpu_percent(psutil: Any) -> float:
        try:
            value = _as_number(psutil.cpu_percent(interval=None))
        except Exception as exc:
            logger.warning("host cpu metrics failed (%s)", type(exc).__name__)
            return 0.0
        return 0.0 if value is None else _clamp(value, 0.0, 100.0)

    @staticmethod
    def _memory(psutil: Any) -> tuple[int, int, int, float]:
        try:
            memory = psutil.virtual_memory()
            total = max(0, int(memory.total))
            used = max(0, int(memory.used))
            available = max(0, int(memory.available))
            percent = _as_number(memory.percent)
        except Exception as exc:
            logger.warning("host memory metrics failed (%s)", type(exc).__name__)
            return 0, 0, 0, 0.0
        bounded = 0.0 if percent is None else _clamp(percent, 0.0, 100.0)
        return total, used, available, bounded

    @staticmethod
    def _load_average(psutil: Any) -> list[float]:
        try:
            values = [float(value) for value in psutil.getloadavg()]
        except (AttributeError, OSError, TypeError, ValueError):
            return []
        return values if len(values) == 3 else []

    def _disks(self) -> list[DiskUsage]:
        seen: set[str] = set()
        disks: list[DiskUsage] = []
        for label, path in self._disk_candidates():
            key = self._path_key(path)
            if key in seen:
                continue
            seen.add(key)
            try:
                usage = shutil.disk_usage(path)
            except (OSError, ValueError) as exc:
                logger.warning("host disk metrics skipped for %s (%s)", label, type(exc).__name__)
                continue
            total = max(0, int(usage.total))
            used = max(0, int(usage.used))
            free = max(0, int(usage.free))
            percent = used / total * 100.0 if total > 0 else 0.0
            disks.append(
                DiskUsage(
                    mount=label,
                    total_bytes=total,
                    used_bytes=used,
                    free_bytes=free,
                    percent=_clamp(percent, 0.0, 100.0),
                )
            )
        return disks

    def _disk_candidates(self) -> list[tuple[str, Path]]:
        """Return ``(logical mount, path inside the agent)`` pairs."""
        candidates: list[tuple[str, Path]] = [("/", self._settings.hostfs)]
        for mount in self._settings.disk_mounts:
            resolved = self._resolve_host_mount(mount)
            if resolved is not None:
                candidates.append((str(mount), resolved))
        return candidates

    def _resolve_host_mount(self, mount: Path) -> Path | None:
        """Map a host path to its view under ``settings.hostfs`` when possible."""
        try:
            if not mount.is_absolute():
                return None
            if mount == Path("/"):
                return self._settings.hostfs
            target = self._settings.hostfs / mount.relative_to("/")
            if target.exists():
                return target
            if mount.exists():
                return mount
        except (OSError, ValueError) as exc:
            logger.warning("host disk mount resolution failed (%s)", type(exc).__name__)
            return None
        return None

    @staticmethod
    def _path_key(path: Path) -> str:
        try:
            return os.path.realpath(str(path))
        except OSError:
            return os.path.normpath(str(path))


class MetricsService:
    """Async facade used by the event stream; never raises."""

    def __init__(
        self,
        settings: AgentSettings,
        host_probe: HostMetricsProbe | None = None,
        container_collector: ContainerMetricsCollector | None = None,
    ) -> None:
        self._host_probe: HostMetricsProbe = (
            HostMetricsProbe(settings) if host_probe is None else host_probe
        )
        self._container_collector: ContainerMetricsCollector = (
            DockerSdkMetricsCollector() if container_collector is None else container_collector
        )

    async def host(self) -> HostMetrics:
        """Collect host metrics off the event loop; neutral values on failure."""
        try:
            return await asyncio.to_thread(self._host_probe.collect)
        except Exception as exc:
            logger.warning("host metrics collection failed (%s)", type(exc).__name__)
            return neutral_host_metrics()

    async def projects(
        self,
        registry: Mapping[str, RegistryEntry],
    ) -> dict[str, ProjectMetrics]:
        """Collect and aggregate container metrics; ``{}`` on failure."""
        try:
            metrics = await asyncio.to_thread(self._container_collector.collect)
        except Exception as exc:
            logger.warning("container metrics collection failed (%s)", type(exc).__name__)
            return {}
        try:
            return aggregate_project_metrics(metrics, registry)
        except Exception as exc:
            logger.warning("project metrics aggregation failed (%s)", type(exc).__name__)
            return {}
