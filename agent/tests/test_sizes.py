"""Unit tests for project directory sizes.

No test runs Docker or ddev: directory walks use real temporary directories,
the size callback is injected through ``SizeService`` and unreadable entries
are simulated through ``os.scandir`` doubles. The concurrency test uses a
thread-safe counter and ``time.sleep`` because the walk runs in a worker
thread, exactly like the production code.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from hub_agent.config import AgentSettings
from hub_agent.models import ProjectState
from hub_agent.registry import RegistryEntry
from hub_agent.sizes import (
    MAX_CONCURRENT_SIZES,
    SizeInfo,
    SizeService,
    apply_size,
    compute_directory_size,
    format_bytes,
)

_ScandirPath = str | bytes | os.PathLike[str] | os.PathLike[bytes]


def make_entry(name: str, approot: Path | None, *, outside_root: bool = False) -> RegistryEntry:
    return RegistryEntry(
        name=name,
        approot=approot,
        docroot=None,
        type=None,
        outside_root=outside_root,
        raw={},
    )


class FakeClock:
    def __init__(self, value: float = 1000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


class _FakeScandir:
    def __init__(self, entries: list[object]) -> None:
        self._entries = entries

    def __iter__(self) -> Iterator[object]:
        return iter(self._entries)

    def close(self) -> None:
        return None


class _UnreadableEntry:
    def __init__(self, path: Path) -> None:
        self.name = path.name
        self.path = str(path)

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        return False

    def is_file(self, *, follow_symlinks: bool = True) -> bool:
        return True

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        raise PermissionError("denied")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, "0 B"),
        (1023, "1023 B"),
        (1024, "1.0 KB"),
        (1536, "1.5 KB"),
        (1024 * 1024, "1.0 MB"),
        (1024 * 1024 * 1024, "1.0 GB"),
        (int(4.2 * 1024**3), "4.2 GB"),
        (1024**4, "1.0 TB"),
        (-1, "0 B"),
        (-1024 * 1024, "0 B"),
    ],
)
def test_format_bytes(value: int, expected: str) -> None:
    assert format_bytes(value) == expected


def test_compute_directory_size_sums_nested_files(tmp_path: Path) -> None:
    root = tmp_path / "project"
    nested = root / "vendor" / "lib"
    nested.mkdir(parents=True)
    (root / "index.php").write_bytes(b"x" * 10)
    (nested / "library.php").write_bytes(b"y" * 25)

    assert compute_directory_size(root) == 35


def test_compute_directory_size_ignores_symlink(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "real.txt").write_bytes(b"a" * 7)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big.bin").write_bytes(b"b" * 4096)
    try:
        (root / "link-file").symlink_to(outside / "big.bin")
        (root / "link-dir").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")

    assert compute_directory_size(root) == 7


def test_compute_directory_size_ignores_unreadable_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "project"
    secret = root / "secret"
    secret.mkdir(parents=True)
    (root / "ok.txt").write_bytes(b"c" * 7)
    (root / "locked.txt").write_bytes(b"d" * 3)
    (secret / "hidden.bin").write_bytes(b"e" * 100)

    original_scandir = os.scandir

    def fake_scandir(path: _ScandirPath) -> object:
        text = os.fsdecode(path)
        current = Path(text)
        if current == secret:
            raise PermissionError("denied")
        if current == root:
            entries: list[object] = []
            for entry in original_scandir(text):
                if entry.name == "locked.txt":
                    entries.append(_UnreadableEntry(Path(entry.path)))
                else:
                    entries.append(entry)
            return _FakeScandir(entries)
        return original_scandir(text)

    monkeypatch.setattr(os, "scandir", fake_scandir)

    assert compute_directory_size(root) == 7


def test_compute_directory_size_missing_path_returns_zero(tmp_path: Path) -> None:
    assert compute_directory_size(tmp_path / "does-not-exist") == 0


def test_compute_directory_size_file_path_returns_zero(tmp_path: Path) -> None:
    target = tmp_path / "file.txt"
    target.write_bytes(b"x" * 12)

    assert compute_directory_size(target) == 0


async def test_refresh_uses_ttl_force_and_invalidate(tmp_path: Path) -> None:
    clock = FakeClock()
    calls: list[Path] = []

    def size_fn(path: Path) -> int:
        calls.append(path)
        return 2048

    service = SizeService(
        AgentSettings(),
        size_fn=size_fn,
        ttl_seconds=10.0,
        clock=clock,
    )
    registry = {"demo": make_entry("demo", tmp_path)}

    one = await service.refresh(registry)
    assert one["demo"].bytes == 2048
    assert len(calls) == 1

    two = await service.refresh(registry)
    assert two["demo"] == one["demo"]
    assert len(calls) == 1

    clock.value += 11.0
    three = await service.refresh(registry)
    assert three["demo"].computed_at == clock.value
    assert len(calls) == 2

    await service.refresh(registry, force=True)
    assert len(calls) == 3

    service.invalidate("demo")
    assert service.should_refresh("demo")
    await service.refresh(registry)
    assert len(calls) == 4


async def test_refresh_caps_concurrency_at_two(tmp_path: Path) -> None:
    lock = threading.Lock()
    state = {"active": 0, "peak": 0}

    def size_fn(path: Path) -> int:
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
        time.sleep(0.05)
        with lock:
            state["active"] -= 1
        return 1024

    entries: dict[str, RegistryEntry] = {}
    for index in range(5):
        target = tmp_path / f"project-{index}"
        target.mkdir()
        entries[target.name] = make_entry(target.name, target)

    service = SizeService(AgentSettings(), size_fn=size_fn)

    results = await service.refresh(entries, force=True)

    assert state["peak"] <= MAX_CONCURRENT_SIZES
    assert state["peak"] == 2
    assert {info.bytes for info in results.values()} == {1024}


async def test_refresh_isolates_one_failure(tmp_path: Path) -> None:
    good = tmp_path / "good"
    good.mkdir()
    bad = tmp_path / "bad"
    bad.mkdir()

    def size_fn(path: Path) -> int:
        if path.name == "bad":
            raise ValueError("boom")
        return 4096

    registry = {
        "good": make_entry("good", good),
        "bad": make_entry("bad", bad),
    }
    service = SizeService(AgentSettings(), size_fn=size_fn)

    results = await service.refresh(registry, force=True)

    assert results["good"].bytes == 4096
    assert results["good"].label == "4.0 KB"
    assert results["bad"].bytes == 0
    assert results["bad"].label == "0 B"


async def test_compute_skips_missing_and_outside_root(tmp_path: Path) -> None:
    calls: list[Path] = []

    def size_fn(path: Path) -> int:
        calls.append(path)
        return 1

    service = SizeService(AgentSettings(), size_fn=size_fn)
    existing = tmp_path / "existing"
    existing.mkdir()

    outside = await service.compute(make_entry("outside", existing, outside_root=True))
    missing = await service.compute(make_entry("missing", None))
    absent = await service.compute(make_entry("absent", tmp_path / "nope"))

    for info in (outside, missing, absent):
        assert info.bytes == 0
        assert info.label == "0 B"
    assert calls == []


def _make_registry(tmp_path: Path, count: int) -> dict[str, RegistryEntry]:
    registry: dict[str, RegistryEntry] = {}
    for index in range(count):
        target = tmp_path / f"project-{index}"
        target.mkdir()
        registry[target.name] = make_entry(target.name, target)
    return registry


async def test_refresh_limit_none_computes_all_pending(tmp_path: Path) -> None:
    calls: list[Path] = []

    def size_fn(path: Path) -> int:
        calls.append(path)
        return 100

    registry = _make_registry(tmp_path, 4)
    service = SizeService(AgentSettings(), size_fn=size_fn)

    results = await service.refresh(registry, limit=None)

    assert list(results) == list(registry)
    assert len(calls) == 4


async def test_refresh_limit_bounds_computation_and_later_ticks(tmp_path: Path) -> None:
    calls: list[Path] = []

    def size_fn(path: Path) -> int:
        calls.append(path)
        return 100

    registry = _make_registry(tmp_path, 4)
    service = SizeService(AgentSettings(), size_fn=size_fn)

    first = await service.refresh(registry, limit=2)

    assert list(first) == list(registry)[:2]
    assert len(calls) == 2

    second = await service.refresh(registry, limit=2)

    assert list(second) == list(registry)
    assert len(calls) == 4


async def test_refresh_limit_returns_cached_entries(tmp_path: Path) -> None:
    clock = FakeClock()
    calls: list[Path] = []

    def size_fn(path: Path) -> int:
        calls.append(path)
        return 512

    registry = _make_registry(tmp_path, 4)
    service = SizeService(
        AgentSettings(),
        size_fn=size_fn,
        ttl_seconds=10.0,
        clock=clock,
    )
    first = await service.refresh(registry, force=True)
    assert len(calls) == 4

    clock.value += 11.0
    second = await service.refresh(registry, limit=1)

    assert list(second) == list(registry)
    assert len(calls) == 5
    recomputed = next(iter(registry))
    assert second[recomputed].computed_at == clock.value
    for name in list(registry)[1:]:
        assert second[name] == first[name]


async def test_refresh_limit_non_positive_computes_nothing(tmp_path: Path) -> None:
    clock = FakeClock()
    calls: list[Path] = []

    def size_fn(path: Path) -> int:
        calls.append(path)
        return 100

    registry = _make_registry(tmp_path, 3)
    service = SizeService(
        AgentSettings(),
        size_fn=size_fn,
        ttl_seconds=10.0,
        clock=clock,
    )

    assert await service.refresh(registry, limit=0) == {}
    assert await service.refresh(registry, limit=-5) == {}
    assert calls == []

    cached = await service.refresh(registry, force=True)
    clock.value += 11.0

    assert await service.refresh(registry, limit=0) == cached
    assert len(calls) == 3


def test_apply_size_updates_both_fields() -> None:
    state = ProjectState(name="demo")
    info = SizeInfo(name="demo", bytes=2048, label="2.0 KB", computed_at=42.0)

    updated = apply_size(state, info)

    assert updated.disk_bytes == 2048
    assert updated.disk_label == "2.0 KB"
    assert state.disk_bytes == 0
    assert state.disk_label == ""
