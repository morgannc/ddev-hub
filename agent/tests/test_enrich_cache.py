"""Unit tests for the filesystem enrichment cache.

The cache keys the CMS/git reads on a ``(mtime_ns, size)`` signature and a TTL.
Everything here runs against temporary directories with an in-memory clock and
a fake describe runner: no Docker, no ``ddev`` and no file access outside the
test tree.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import hub_agent.enrich as enrich_module
from hub_agent.config import AgentSettings
from hub_agent.enrich import ConfigFields, EnrichmentService
from hub_agent.models import ProjectState
from hub_agent.registry import RegistryEntry

FIXTURES = Path(__file__).parent / "fixtures" / "composer"


def make_entry(
    name: str = "demo",
    approot: Path | None = None,
    docroot: str | None = None,
) -> RegistryEntry:
    return RegistryEntry(
        name=name,
        approot=approot,
        docroot=docroot,
        type=None,
        outside_root=False,
        raw={},
    )


def make_approot(tmp_path: Path, name: str = "demo") -> Path:
    path = tmp_path / "projects" / name
    path.mkdir(parents=True)
    return path


def write_composer(approot: Path, fixture: str) -> Path:
    path = approot / "composer.lock"
    path.write_text((FIXTURES / fixture).read_text(encoding="utf-8"), encoding="utf-8")
    return path


class FakeRunner:
    """DescribeRunner double counting calls."""

    def __init__(self, text: str = "") -> None:
        self._text = text
        self.calls = 0

    async def run(self, approot: Path) -> str:
        self.calls += 1
        return self._text


class FakeConfigReader:
    """Config reader double recording calls."""

    def __init__(self, fields: ConfigFields | None) -> None:
        self.fields = fields
        self.calls = 0

    def __call__(self, entry: RegistryEntry) -> ConfigFields | None:
        self.calls += 1
        return self.fields


class FakeClock:
    """Manually advanced monotonic clock."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def count_file_reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Wrap the module-level reader so every real read is counted."""
    calls: list[int] = []
    original = enrich_module._read_project_files

    def reader(approot: Path, docroot: str) -> tuple[object, str, str | None]:
        calls.append(1)
        return original(approot, docroot)

    monkeypatch.setattr(enrich_module, "_read_project_files", reader)
    return calls


def make_service(
    *,
    runner: FakeRunner,
    clock: FakeClock,
    reader: FakeConfigReader | None = None,
    files_ttl_seconds: float = 600.0,
) -> EnrichmentService:
    return EnrichmentService(
        AgentSettings(),
        runner=runner,
        config_reader=reader if reader is not None else FakeConfigReader(None),
        describe_ttl_seconds=600.0,
        clock=clock,
        files_ttl_seconds=files_ttl_seconds,
    )


async def test_unchanged_signature_reads_files_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    approot = make_approot(tmp_path)
    write_composer(approot, "drupal.json")
    calls = count_file_reads(monkeypatch)
    service = make_service(runner=FakeRunner(), clock=FakeClock())
    entry = make_entry(approot=approot)
    state = ProjectState(name="demo", status="running")

    first = await service.enrich(entry, state)
    second = await service.enrich(entry, state)

    assert len(calls) == 1
    assert first.cms == "Drupal"
    assert second.cms == "Drupal"
    assert second.cms_version == "11.0.1"


async def test_mtime_change_invalidates_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    approot = make_approot(tmp_path)
    lock = write_composer(approot, "drupal.json")
    calls = count_file_reads(monkeypatch)
    service = make_service(runner=FakeRunner(), clock=FakeClock())
    entry = make_entry(approot=approot)
    state = ProjectState(name="demo", status="running")

    first = await service.enrich(entry, state)
    assert first.cms == "Drupal"

    lock.write_text((FIXTURES / "laravel.json").read_text(encoding="utf-8"), encoding="utf-8")
    stat = lock.stat()
    os.utime(lock, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    second = await service.enrich(entry, state)

    assert len(calls) == 2
    assert second.cms == "Laravel"
    assert second.cms_version == "11.31.0"


async def test_ttl_expiry_rereads_identical_signature(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    approot = make_approot(tmp_path)
    write_composer(approot, "drupal.json")
    calls = count_file_reads(monkeypatch)
    clock = FakeClock()
    service = make_service(runner=FakeRunner(), clock=clock, files_ttl_seconds=10.0)
    entry = make_entry(approot=approot)
    state = ProjectState(name="demo", status="running")

    await service.enrich(entry, state)
    clock.now = 5.0
    await service.enrich(entry, state)
    assert len(calls) == 1

    clock.now = 11.0
    await service.enrich(entry, state)
    assert len(calls) == 2


async def test_refresh_files_bypasses_valid_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    approot = make_approot(tmp_path)
    write_composer(approot, "drupal.json")
    calls = count_file_reads(monkeypatch)
    service = make_service(runner=FakeRunner(), clock=FakeClock())
    entry = make_entry(approot=approot)
    state = ProjectState(name="demo", status="running")

    await service.enrich(entry, state)
    await service.enrich(entry, state, refresh_files=True)

    assert len(calls) == 2


async def test_include_describe_false_applies_cached_fields_without_runner(
    tmp_path: Path,
) -> None:
    approot = make_approot(tmp_path)
    runner = FakeRunner('{"raw": {"type": "drupal", "php_version": "8.3", "docroot": "web"}}')
    clock = FakeClock()
    service = make_service(runner=runner, clock=clock)
    entry = make_entry(approot=approot)
    state = ProjectState(name="demo", status="running")

    await service.enrich(entry, state)
    assert runner.calls == 1

    clock.now = 10_000.0
    enriched = await service.enrich(entry, state, include_describe=False)

    assert runner.calls == 1
    assert enriched.type == "drupal"
    assert enriched.php_version == "8.3"


async def test_include_describe_false_without_cache_uses_config(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    runner = FakeRunner('{"raw": {"type": "drupal", "php_version": "8.3"}}')
    reader = FakeConfigReader(ConfigFields(type="php", php_version="8.2"))
    service = make_service(runner=runner, clock=FakeClock(), reader=reader)
    entry = make_entry(approot=approot)
    state = ProjectState(name="demo", status="running")

    enriched = await service.enrich(entry, state, include_describe=False)

    assert runner.calls == 0
    assert reader.calls == 1
    assert enriched.type == "php"
    assert enriched.php_version == "8.2"


async def test_force_bypasses_describe_ttl(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    runner = FakeRunner('{"raw": {"type": "drupal"}}')
    service = make_service(runner=runner, clock=FakeClock())
    entry = make_entry(approot=approot)
    state = ProjectState(name="demo", status="running")

    await service.enrich(entry, state)
    await service.enrich(entry, state)
    assert runner.calls == 1

    await service.enrich(entry, state, force=True)
    assert runner.calls == 2


async def test_project_without_approot_returns_valid_state(tmp_path: Path) -> None:
    service = make_service(runner=FakeRunner(), clock=FakeClock())
    state = ProjectState(name="demo", status="running", php_version="8.4")

    without_root = await service.enrich(make_entry(approot=None), state)
    assert without_root == state

    empty_root = await service.enrich(make_entry(approot=make_approot(tmp_path)), state)
    assert empty_root == state


async def test_docroot_is_honoured_by_cache(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    version = approot / "web" / "wp-includes" / "version.php"
    version.parent.mkdir(parents=True)
    version.write_text(
        (Path(__file__).parent / "fixtures" / "wordpress" / "version.php").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    service = make_service(runner=FakeRunner(), clock=FakeClock())
    state = ProjectState(name="demo", status="running")

    enriched = await service.enrich(make_entry(approot=approot, docroot="web"), state)

    assert enriched.cms == "WordPress"
    assert enriched.cms_version == "6.7.1"
