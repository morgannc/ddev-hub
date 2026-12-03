"""Unit tests for host and container metrics.

No test loads the Docker SDK or talks to a daemon: fakes are injected through
``MetricsService`` and ``psutil`` is replaced in ``sys.modules``. The host
probe is exercised with real temporary directories so ``shutil.disk_usage``
stays deterministic and read-only.
"""

from __future__ import annotations

import shutil
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace

import pytest

from hub_agent.config import AgentSettings
from hub_agent.docker_state import LABEL_COMPOSE_SERVICE, LABEL_SITE_NAME
from hub_agent.metrics import (
    DockerSdkMetricsCollector,
    HostMetricsProbe,
    MetricsService,
    aggregate_project_metrics,
    compute_cpu_percent,
    parse_container_stats,
)
from hub_agent.models import ContainerMetrics, HostMetrics
from hub_agent.registry import RegistryEntry


class FakePsutil:
    """Minimal psutil stand-in; records ``PROCFS_PATH`` assignments."""

    def __init__(
        self,
        *,
        cpu: float = 12.5,
        memory: SimpleNamespace | None = None,
        load: tuple[float, ...] = (0.5, 0.25, 0.1),
    ) -> None:
        self.PROCFS_PATH = ""
        self._cpu = cpu
        self._memory = memory or SimpleNamespace(
            total=8_000,
            used=3_000,
            available=5_000,
            percent=37.5,
        )
        self._load = load

    def cpu_percent(self, interval: float | None = None) -> float:
        assert interval is None
        return self._cpu

    def virtual_memory(self) -> SimpleNamespace:
        return self._memory

    def getloadavg(self) -> tuple[float, ...]:
        return self._load


def record_disk_usage(
    monkeypatch: pytest.MonkeyPatch,
    *,
    total: int = 200,
    used: int = 50,
    free: int = 150,
) -> list[Path]:
    """Replace ``shutil.disk_usage`` and record the probed paths."""
    calls: list[Path] = []

    def fake_disk_usage(path: object) -> SimpleNamespace:
        calls.append(Path(str(path)))
        return SimpleNamespace(total=total, used=used, free=free)

    monkeypatch.setattr(shutil, "disk_usage", fake_disk_usage)
    return calls


class FakeHostProbe(HostMetricsProbe):
    def __init__(self, result: HostMetrics) -> None:
        self.result = result
        self.calls = 0

    def collect(self) -> HostMetrics:
        self.calls += 1
        return self.result


class RaisingHostProbe(HostMetricsProbe):
    def __init__(self) -> None:
        super().__init__(AgentSettings())

    def collect(self) -> HostMetrics:
        raise RuntimeError("host probe failed")


class FakeCollector:
    def __init__(self, items: list[ContainerMetrics]) -> None:
        self.items = items
        self.calls = 0

    def collect(self) -> list[ContainerMetrics]:
        self.calls += 1
        return list(self.items)


class RaisingCollector:
    def collect(self) -> list[ContainerMetrics]:
        raise RuntimeError("docker unavailable")


def make_entry(name: str) -> RegistryEntry:
    return RegistryEntry(
        name=name,
        approot=None,
        docroot=None,
        type=None,
        outside_root=False,
        raw={},
    )


def make_container(
    site: str | None,
    *,
    cpu: float = 1.0,
    memory: int = 1024 * 1024,
    name: str = "ddev-alpha-web",
    service: str | None = "web",
) -> ContainerMetrics:
    return ContainerMetrics(
        container_id=f"id-{name}",
        name=name,
        site_name=site,
        service=service,
        cpu_percent=cpu,
        memory_bytes=memory,
        memory_limit_bytes=1024 * 1024 * 1024,
        memory_percent=0.1,
    )


def make_host_metrics() -> HostMetrics:
    return HostMetrics(
        cpu_percent=33.0,
        memory_total_bytes=16_000,
        memory_used_bytes=4_000,
        memory_available_bytes=12_000,
        memory_percent=25.0,
        load_average=[0.1, 0.2, 0.3],
        disks=[],
        timestamp="2026-01-01T00:00:00+00:00",
    )


def cpu_stats(
    *,
    total: int,
    system: int,
    previous_total: int,
    previous_system: int,
    online: int | None = None,
    percpu: list[int] | None = None,
) -> dict[str, object]:
    current: dict[str, object] = {
        "cpu_usage": {"total_usage": total},
        "system_cpu_usage": system,
    }
    if online is not None:
        current["online_cpus"] = online
    if percpu is not None:
        current["cpu_usage"] = {"total_usage": total, "percpu_usage": percpu}
    return {
        "cpu_stats": current,
        "precpu_stats": {
            "cpu_usage": {"total_usage": previous_total},
            "system_cpu_usage": previous_system,
        },
    }


def test_compute_cpu_percent_nominal() -> None:
    stats = cpu_stats(total=200, system=2_000, previous_total=100, previous_system=1_000, online=2)

    assert compute_cpu_percent(stats) == pytest.approx(20.0)


def test_compute_cpu_percent_uses_percpu_when_online_missing() -> None:
    stats = cpu_stats(
        total=200,
        system=2_000,
        previous_total=100,
        previous_system=1_000,
        percpu=[1, 2, 3, 4],
    )

    assert compute_cpu_percent(stats) == pytest.approx(40.0)


def test_compute_cpu_percent_without_precpu_is_zero() -> None:
    stats = {
        "cpu_stats": {
            "cpu_usage": {"total_usage": 200},
            "system_cpu_usage": 2_000,
            "online_cpus": 2,
        }
    }

    assert compute_cpu_percent(stats) == 0.0


def test_compute_cpu_percent_zero_or_negative_delta_is_zero() -> None:
    same = cpu_stats(total=200, system=2_000, previous_total=200, previous_system=2_000, online=2)
    reversed_delta = cpu_stats(
        total=100,
        system=2_000,
        previous_total=200,
        previous_system=1_000,
        online=2,
    )

    assert compute_cpu_percent(same) == 0.0
    assert compute_cpu_percent(reversed_delta) == 0.0


def test_compute_cpu_percent_is_bounded_to_online_cpus() -> None:
    stats = cpu_stats(
        total=100_000,
        system=1_000,
        previous_total=0,
        previous_system=0,
        online=4,
    )

    assert compute_cpu_percent(stats) == pytest.approx(400.0)


def test_compute_cpu_percent_unknown_cpu_count_is_bounded_to_100() -> None:
    stats = {
        "cpu_stats": {
            "cpu_usage": {"total_usage": 100_000},
            "system_cpu_usage": 1_000,
        },
        "precpu_stats": {
            "cpu_usage": {"total_usage": 0},
            "system_cpu_usage": 0,
        },
    }

    assert compute_cpu_percent(stats) == pytest.approx(100.0)


def test_compute_cpu_percent_invalid_payload_is_zero() -> None:
    assert compute_cpu_percent({}) == 0.0
    assert compute_cpu_percent({"cpu_stats": "nope"}) == 0.0
    assert compute_cpu_percent({"cpu_stats": {"cpu_usage": {"total_usage": True}}}) == 0.0


def test_parse_container_stats_subtracts_inactive_file() -> None:
    stats = {
        "cpu_stats": {
            "cpu_usage": {"total_usage": 20},
            "system_cpu_usage": 200,
            "online_cpus": 1,
        },
        "precpu_stats": {
            "cpu_usage": {"total_usage": 10},
            "system_cpu_usage": 100,
        },
        "memory_stats": {
            "usage": 10_000,
            "limit": 40_000,
            "stats": {"inactive_file": 2_000, "cache": 3_000},
        },
    }

    parsed = parse_container_stats(
        stats,
        container_id="abc",
        name="ddev-alpha-web",
        site_name="alpha",
        service="web",
    )

    assert parsed.container_id == "abc"
    assert parsed.name == "ddev-alpha-web"
    assert parsed.site_name == "alpha"
    assert parsed.service == "web"
    assert parsed.memory_bytes == 8_000
    assert parsed.memory_limit_bytes == 40_000
    assert parsed.memory_percent == pytest.approx(20.0)
    assert parsed.cpu_percent == pytest.approx(10.0)


def test_parse_container_stats_falls_back_to_cache() -> None:
    stats = {"memory_stats": {"usage": 1_000, "limit": 4_000, "stats": {"cache": 250}}}

    parsed = parse_container_stats(
        stats,
        container_id="abc",
        name="n",
        site_name=None,
        service=None,
    )

    assert parsed.memory_bytes == 750
    assert parsed.memory_percent == pytest.approx(18.75)


def test_parse_container_stats_handles_missing_memory() -> None:
    parsed = parse_container_stats({}, container_id="abc", name="n", site_name=None, service=None)

    assert parsed.cpu_percent == 0.0
    assert parsed.memory_bytes == 0
    assert parsed.memory_limit_bytes == 0
    assert parsed.memory_percent == 0.0


def test_parse_container_stats_clamps_negative_and_over_limit() -> None:
    below_cache = parse_container_stats(
        {"memory_stats": {"usage": 100, "limit": 1_000, "stats": {"cache": 500}}},
        container_id="a",
        name="n",
        site_name=None,
        service=None,
    )
    over_limit = parse_container_stats(
        {"memory_stats": {"usage": 5_000, "limit": 1_000}},
        container_id="a",
        name="n",
        site_name=None,
        service=None,
    )

    assert below_cache.memory_bytes == 0
    assert below_cache.memory_percent == 0.0
    assert over_limit.memory_bytes == 5_000
    assert over_limit.memory_percent == pytest.approx(100.0)


def test_aggregate_project_metrics_sums_and_drops_unknown_sites() -> None:
    registry: Mapping[str, RegistryEntry] = {
        "alpha": make_entry("alpha"),
        "beta": make_entry("beta"),
    }
    metrics = [
        make_container("alpha", cpu=10.0, memory=100 * 1024 * 1024, name="a-web"),
        make_container("alpha", cpu=5.0, memory=50 * 1024 * 1024, name="a-db"),
        make_container("beta", cpu=1.0, memory=1024 * 1024, name="b-web"),
        make_container("gamma", cpu=99.0, memory=999 * 1024 * 1024, name="g-web"),
        make_container(None, cpu=99.0, memory=999 * 1024 * 1024, name="orphan"),
    ]

    aggregated = aggregate_project_metrics(metrics, registry)

    assert set(aggregated) == {"alpha", "beta"}
    assert aggregated["alpha"].cpu_percent == pytest.approx(15.0)
    assert aggregated["alpha"].memory_mb == pytest.approx(150.0)
    assert aggregated["alpha"].container_count == 2
    assert aggregated["beta"].cpu_percent == pytest.approx(1.0)
    assert aggregated["beta"].memory_mb == pytest.approx(1.0)
    assert aggregated["beta"].container_count == 1


def test_aggregate_project_metrics_clamps_negative_values() -> None:
    registry: Mapping[str, RegistryEntry] = {"alpha": make_entry("alpha")}
    metrics = [
        make_container("alpha", cpu=-5.0, memory=-100, name="a-neg"),
        make_container("alpha", cpu=10.0, memory=2 * 1024 * 1024, name="a-pos"),
    ]

    aggregated = aggregate_project_metrics(metrics, registry)

    assert aggregated["alpha"].cpu_percent == pytest.approx(10.0)
    assert aggregated["alpha"].memory_mb == pytest.approx(2.0)
    assert aggregated["alpha"].container_count == 2


def test_aggregate_project_metrics_empty() -> None:
    assert aggregate_project_metrics([], {"alpha": make_entry("alpha")}) == {}


async def test_metrics_service_returns_host_and_project_values() -> None:
    host_metrics = make_host_metrics()
    host_probe = FakeHostProbe(host_metrics)
    container = make_container("alpha", cpu=2.5, memory=3 * 1024 * 1024)
    collector = FakeCollector([container])
    service = MetricsService(AgentSettings(), host_probe=host_probe, container_collector=collector)
    registry = {"alpha": make_entry("alpha")}

    host = await service.host()
    projects = await service.projects(registry)

    assert host == host_metrics
    assert host_probe.calls == 1
    assert collector.calls == 1
    assert projects["alpha"].cpu_percent == pytest.approx(2.5)
    assert projects["alpha"].memory_mb == pytest.approx(3.0)
    assert projects["alpha"].container_count == 1


async def test_metrics_service_swallows_collector_error() -> None:
    service = MetricsService(
        AgentSettings(),
        host_probe=FakeHostProbe(make_host_metrics()),
        container_collector=RaisingCollector(),
    )

    assert await service.projects({"alpha": make_entry("alpha")}) == {}


async def test_metrics_service_swallows_host_error() -> None:
    service = MetricsService(
        AgentSettings(),
        host_probe=RaisingHostProbe(),
        container_collector=FakeCollector([]),
    )

    host = await service.host()

    assert host.cpu_percent == 0.0
    assert host.memory_total_bytes == 0
    assert host.disks == []
    assert host.load_average == []


def test_host_probe_reads_fake_psutil_and_deduplicates_disks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    hostfs = tmp_path / "hostfs"
    data = tmp_path / "data"
    missing = tmp_path / "missing"
    procfs = tmp_path / "proc"
    hostfs.mkdir()
    data.mkdir()
    procfs.mkdir()

    fake = FakePsutil(cpu=42.5)
    monkeypatch.setitem(sys.modules, "psutil", fake)
    settings = AgentSettings(
        host_proc=procfs,
        hostfs=hostfs,
        disk_mounts=(hostfs, missing, data),
    )

    result = HostMetricsProbe(settings).collect()

    assert str(procfs) == fake.PROCFS_PATH
    assert result.cpu_percent == pytest.approx(42.5)
    assert result.memory_total_bytes == 8_000
    assert result.memory_used_bytes == 3_000
    assert result.memory_available_bytes == 5_000
    assert result.memory_percent == pytest.approx(37.5)
    assert result.load_average == [0.5, 0.25, 0.1]
    assert result.timestamp.endswith("+00:00")
    assert [disk.mount for disk in result.disks] == ["/", str(data)]
    assert all(0.0 <= disk.percent <= 100.0 for disk in result.disks)
    assert all(disk.total_bytes > 0 for disk in result.disks)
    assert "docker" not in sys.modules


def test_host_probe_root_mount_is_read_under_hostfs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    hostfs = tmp_path / "hostfs"
    hostfs.mkdir()
    monkeypatch.setitem(sys.modules, "psutil", FakePsutil())
    calls = record_disk_usage(monkeypatch)
    settings = AgentSettings(host_proc=tmp_path, hostfs=hostfs, disk_mounts=(Path("/"),))

    result = HostMetricsProbe(settings).collect()

    assert [disk.mount for disk in result.disks] == ["/"]
    assert calls == [hostfs]


def test_host_probe_maps_absolute_mount_under_hostfs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    hostfs = tmp_path / "hostfs"
    users = hostfs / "Users" / "x"
    users.mkdir(parents=True)
    monkeypatch.setitem(sys.modules, "psutil", FakePsutil())
    calls = record_disk_usage(monkeypatch)
    settings = AgentSettings(
        host_proc=tmp_path,
        hostfs=hostfs,
        disk_mounts=(Path("/Users/x"),),
    )

    result = HostMetricsProbe(settings).collect()

    assert [(disk.mount, disk.total_bytes) for disk in result.disks] == [
        ("/", 200),
        ("/Users/x", 200),
    ]
    assert calls == [hostfs, users]


def test_host_probe_ignores_relative_and_missing_mounts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    hostfs = tmp_path / "hostfs"
    hostfs.mkdir()
    monkeypatch.setitem(sys.modules, "psutil", FakePsutil())
    calls = record_disk_usage(monkeypatch)
    settings = AgentSettings(
        host_proc=tmp_path,
        hostfs=hostfs,
        disk_mounts=(Path("relative/mount"), Path("/does/not/exist")),
    )

    result = HostMetricsProbe(settings).collect()

    assert [disk.mount for disk in result.disks] == ["/"]
    assert calls == [hostfs]


def test_host_probe_skips_disk_errors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    hostfs = tmp_path / "hostfs"
    hostfs.mkdir()
    monkeypatch.setitem(sys.modules, "psutil", FakePsutil())

    def failing_disk_usage(path: object) -> SimpleNamespace:
        raise PermissionError(str(path))

    monkeypatch.setattr(shutil, "disk_usage", failing_disk_usage)
    settings = AgentSettings(host_proc=tmp_path, hostfs=hostfs, disk_mounts=(Path("/"),))

    result = HostMetricsProbe(settings).collect()

    assert result.disks == []
    assert result.cpu_percent == 12.5


def test_host_probe_bounds_disk_percent_and_skips_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    hostfs = tmp_path / "hostfs"
    hostfs.mkdir()
    missing = tmp_path / "missing"
    monkeypatch.setitem(sys.modules, "psutil", FakePsutil())

    def fake_disk_usage(path: object) -> SimpleNamespace:
        if str(path) == str(missing):
            raise FileNotFoundError(path)
        return SimpleNamespace(total=200, used=300, free=-50)

    monkeypatch.setattr(shutil, "disk_usage", fake_disk_usage)
    settings = AgentSettings(host_proc=tmp_path / "proc", hostfs=hostfs, disk_mounts=(missing,))

    result = HostMetricsProbe(settings).collect()

    assert len(result.disks) == 1
    assert result.disks[0].percent == pytest.approx(100.0)
    assert result.disks[0].used_bytes == 300
    assert result.disks[0].free_bytes == 0


def test_host_probe_tolerates_bad_load_average(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake = FakePsutil(load=(1.0, 2.0))
    monkeypatch.setitem(sys.modules, "psutil", fake)
    settings = AgentSettings(host_proc=tmp_path, hostfs=tmp_path)

    result = HostMetricsProbe(settings).collect()

    assert result.load_average == []


def test_host_probe_without_psutil_is_neutral(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setitem(sys.modules, "psutil", None)

    result = HostMetricsProbe(AgentSettings(host_proc=tmp_path, hostfs=tmp_path)).collect()

    assert result.cpu_percent == 0.0
    assert result.memory_total_bytes == 0
    assert result.disks == []


class FakeDockerContainer:
    def __init__(self, index: int, *, fail: bool = False) -> None:
        self.id = f"id-{index}"
        self.name = f"ddev-site{index}-web"
        self.labels = {
            LABEL_SITE_NAME: f"site{index}",
            LABEL_COMPOSE_SERVICE: "web",
        }
        self._fail = fail

    def stats(self, stream: bool = True) -> dict[str, object]:
        assert stream is False
        time.sleep(0.05)
        if self._fail:
            raise RuntimeError("stats failed")
        return {"memory_stats": {"usage": 2048, "limit": 4096}}


class FakeContainerCollection:
    def __init__(self, containers: list[FakeDockerContainer]) -> None:
        self._containers = containers

    def list(self, **kwargs: object) -> list[FakeDockerContainer]:
        assert kwargs.get("all") is False
        return list(self._containers)


class FakeDockerClient:
    def __init__(self, containers: list[FakeDockerContainer]) -> None:
        self.containers = FakeContainerCollection(containers)
        self.closed = False

    def close(self) -> None:
        self.closed = True


def test_docker_collector_parallelizes_stats_and_isolates_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    containers = [FakeDockerContainer(index) for index in range(8)]
    containers.append(FakeDockerContainer(8, fail=True))
    client = FakeDockerClient(containers)
    monkeypatch.setitem(sys.modules, "docker", SimpleNamespace(from_env=lambda: client))

    collector = DockerSdkMetricsCollector(max_concurrency=8)
    started = time.monotonic()
    results = collector.collect()
    elapsed = time.monotonic() - started

    assert len(results) == 8
    assert {item.site_name for item in results} == {f"site{index}" for index in range(8)}
    assert client.closed is True
    sequential = len(containers) * 0.05
    assert elapsed < sequential * 0.75


def test_docker_collector_clamps_concurrency_to_at_least_one() -> None:
    assert DockerSdkMetricsCollector(max_concurrency=0)._max_concurrency == 1
    assert DockerSdkMetricsCollector(max_concurrency=-3)._max_concurrency == 1
    assert DockerSdkMetricsCollector(max_concurrency=4)._max_concurrency == 4


def test_no_test_imports_the_docker_sdk() -> None:
    assert "docker" not in sys.modules
