"""Unit tests for Docker correlation and project status.

No test loads the Docker SDK or talks to a daemon: a ``FakeLister`` supplies
``ContainerSnapshot`` objects, including via Docker-like mappings.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace

import pytest

from hub_agent.config import AgentSettings
from hub_agent.docker_state import ContainerLister, ContainerSnapshot, DockerState
from hub_agent.models import ProjectState, ProjectStatus
from hub_agent.registry import RegistryEntry


class FakeLister:
    """ContainerLister double returning a fixed snapshot list."""

    def __init__(self, containers: list[ContainerSnapshot]) -> None:
        self.containers = containers
        self.calls = 0

    def list_containers(self) -> list[ContainerSnapshot]:
        self.calls += 1
        return list(self.containers)


class RaisingLister:
    """ContainerLister double whose backend always fails."""

    def list_containers(self) -> list[ContainerSnapshot]:
        raise RuntimeError("docker unavailable")


def make_settings(tmp_path: Path, site_name: str = "ddev-hub") -> AgentSettings:
    return AgentSettings(projects_root=tmp_path / "projects", site_name=site_name)


def make_approot(tmp_path: Path, name: str) -> Path:
    path = tmp_path / "projects" / name
    path.mkdir(parents=True)
    return path


def make_entry(
    name: str,
    approot: Path | None,
    *,
    outside_root: bool = False,
    project_type: str | None = None,
) -> RegistryEntry:
    return RegistryEntry(
        name=name,
        approot=approot,
        docroot=None,
        type=project_type,
        outside_root=outside_root,
        raw={},
    )


def make_container(
    name: str,
    site: str,
    service: str | None,
    *,
    state: str = "running",
    health: str | None = None,
    approot: str | None = None,
) -> ContainerSnapshot:
    return ContainerSnapshot(
        id=f"id-{name}",
        name=name,
        site_name=site,
        approot=approot,
        service=service,
        state=state,
        health=health,
    )


async def collect(
    settings: AgentSettings,
    lister: ContainerLister,
    entries: dict[str, RegistryEntry],
    overrides: Mapping[str, ProjectStatus] | None = None,
) -> dict[str, ProjectState]:
    return await DockerState(settings, lister).collect(entries, overrides)


async def test_two_running_containers_is_running(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    approot = make_approot(tmp_path, "alpha")
    lister = FakeLister(
        [
            make_container("ddev-alpha-web", "alpha", "web", approot=str(approot)),
            make_container("ddev-alpha-db", "alpha", "db", approot=str(approot)),
        ]
    )

    states = await collect(settings, lister, {"alpha": make_entry("alpha", approot)})

    assert states["alpha"].status == "running"
    assert lister.calls == 1


async def test_no_container_is_stopped(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    approot = make_approot(tmp_path, "alpha")

    states = await collect(settings, FakeLister([]), {"alpha": make_entry("alpha", approot)})

    assert states["alpha"].status == "stopped"
    assert states["alpha"].services == []


async def test_running_and_exited_is_degraded(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    approot = make_approot(tmp_path, "alpha")
    lister = FakeLister(
        [
            make_container("ddev-alpha-web", "alpha", "web"),
            make_container("ddev-alpha-db", "alpha", "db", state="exited"),
        ]
    )

    states = await collect(settings, lister, {"alpha": make_entry("alpha", approot)})

    assert states["alpha"].status == "degraded"


async def test_running_but_unhealthy_is_degraded(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    approot = make_approot(tmp_path, "alpha")
    lister = FakeLister(
        [
            make_container("ddev-alpha-web", "alpha", "web", health="healthy"),
            make_container("ddev-alpha-db", "alpha", "db", health="unhealthy"),
        ]
    )

    states = await collect(settings, lister, {"alpha": make_entry("alpha", approot)})

    assert states["alpha"].status == "degraded"


async def test_missing_approot_wins_even_with_containers(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    approot = tmp_path / "projects" / "gone"
    lister = FakeLister([make_container("ddev-gone-web", "gone", "web")])

    states = await collect(settings, lister, {"gone": make_entry("gone", approot)})

    assert states["gone"].status == "missing"


@pytest.mark.parametrize(
    ("override", "expected"),
    [("starting", "starting"), ("stopping", "stopping")],
)
async def test_active_override_takes_precedence(
    tmp_path: Path,
    override: ProjectStatus,
    expected: ProjectStatus,
) -> None:
    settings = make_settings(tmp_path)
    approot = make_approot(tmp_path, "alpha")
    lister = FakeLister([make_container("ddev-alpha-web", "alpha", "web")])

    states = await collect(
        settings,
        lister,
        {"alpha": make_entry("alpha", approot)},
        overrides={"alpha": override},
    )

    assert states["alpha"].status == expected


async def test_hub_project_is_self(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    approot = make_approot(tmp_path, "ddev-hub")
    lister = FakeLister([make_container("ddev-ddev-hub-web", "ddev-hub", "web")])

    states = await collect(settings, lister, {"ddev-hub": make_entry("ddev-hub", approot)})

    assert states["ddev-hub"].self is True
    assert states["ddev-hub"].status == "running"


async def test_project_outside_root_is_flagged(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    approot = tmp_path / "elsewhere" / "beta"
    approot.mkdir(parents=True)

    states = await collect(
        settings,
        FakeLister([]),
        {"beta": make_entry("beta", approot, outside_root=True)},
    )

    assert states["beta"].outside_root is True


async def test_services_are_sorted_with_expected_fields(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    approot = make_approot(tmp_path, "alpha")
    lister = FakeLister(
        [
            make_container("ddev-alpha-web", "alpha", "web"),
            make_container("ddev-alpha-db", "alpha", "db", health="healthy"),
            make_container("ddev-alpha-extra", "alpha", "web", state="exited"),
            make_container("ddev-alpha-sidecar", "alpha", None),
        ]
    )

    states = await collect(settings, lister, {"alpha": make_entry("alpha", approot)})

    services = states["alpha"].services
    assert [(service.service, service.name) for service in services] == [
        (None, "ddev-alpha-sidecar"),
        ("db", "ddev-alpha-db"),
        ("web", "ddev-alpha-extra"),
        ("web", "ddev-alpha-web"),
    ]
    assert services[1].status == "running"
    assert services[1].health == "healthy"
    assert all(service.ports == [] for service in services)


async def test_lister_failure_yields_stopped_without_raising(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    approot = make_approot(tmp_path, "alpha")

    states = await collect(settings, RaisingLister(), {"alpha": make_entry("alpha", approot)})

    assert states["alpha"].status == "stopped"


def test_from_mapping_reads_docker_like_keys() -> None:
    snapshot = ContainerSnapshot.from_mapping(
        {
            "Id": "abc123",
            "Name": "ddev-alpha-web",
            "State": "running",
            "Labels": {
                "com.ddev.site-name": "alpha",
                "com.ddev.approot": "/home/alpha",
                "com.docker.compose.service": "web",
            },
            "Health": {"Status": "healthy"},
        }
    )

    assert snapshot.id == "abc123"
    assert snapshot.name == "ddev-alpha-web"
    assert snapshot.site_name == "alpha"
    assert snapshot.approot == "/home/alpha"
    assert snapshot.service == "web"
    assert snapshot.state == "running"
    assert snapshot.health == "healthy"


def test_from_mapping_accepts_nested_state_and_missing_fields() -> None:
    nested = ContainerSnapshot.from_mapping(
        {
            "Id": "abc123",
            "Name": "ddev-alpha-db",
            "State": {"Status": "exited", "Health": {"Status": "unhealthy"}},
        }
    )
    empty = ContainerSnapshot.from_mapping({})

    assert nested.state == "exited"
    assert nested.health == "unhealthy"
    assert empty.id == ""
    assert empty.name == ""
    assert empty.site_name is None
    assert empty.labels == {}


def test_from_sdk_reads_attrs_and_tolerates_gaps() -> None:
    sdk_container = SimpleNamespace(
        id="abc123",
        name="ddev-alpha-web",
        labels={
            "com.ddev.site-name": "alpha",
            "com.ddev.approot": "/home/alpha",
            "com.docker.compose.service": "web",
        },
        attrs={"State": {"Status": "running", "Health": {"Status": "healthy"}}},
    )
    bare = SimpleNamespace()

    snapshot = ContainerSnapshot.from_sdk(sdk_container)

    assert snapshot.id == "abc123"
    assert snapshot.site_name == "alpha"
    assert snapshot.service == "web"
    assert snapshot.state == "running"
    assert snapshot.health == "healthy"
    assert ContainerSnapshot.from_sdk(bare).state == ""


def test_no_test_imports_the_docker_sdk() -> None:
    assert "docker" not in sys.modules
