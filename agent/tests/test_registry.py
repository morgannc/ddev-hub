"""Unit tests for the registry parser and cache.

No test starts Docker or the ddev CLI: fallbacks are injected fakes.
"""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from hub_agent.config import AgentSettings
from hub_agent.registry import (
    ProjectRegistry,
    RegistryEntry,
    parse_ddev_list_json,
    parse_registry_yaml,
)


def make_settings(tmp_path: Path, projects_root: Path) -> AgentSettings:
    return AgentSettings(
        projects_root=projects_root,
        host_config_dir=tmp_path / "host-config",
    )


def make_entry(name: str, approot: Path | None) -> RegistryEntry:
    return RegistryEntry(
        name=name,
        approot=approot,
        docroot=None,
        type=None,
        outside_root=False,
        raw={},
    )


def test_parse_registry_yaml_nominal_keeps_unknown_fields(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    inside = projects_root / "alpha"
    outside = tmp_path / "elsewhere" / "beta"
    text = f"""
alpha:
    approot: {inside}
    docroot: web
    type: php
    unknown_flag: true
    nested:
        key: value
beta:
    approot: {outside}
    docroot: public
    type: drupal
    extra: 42
"""

    entries = parse_registry_yaml(text, projects_root)

    assert set(entries) == {"alpha", "beta"}
    assert entries["alpha"].approot == inside
    assert entries["alpha"].docroot == "web"
    assert entries["alpha"].type == "php"
    assert entries["alpha"].outside_root is False
    assert entries["alpha"].raw["unknown_flag"] is True
    assert entries["alpha"].raw["nested"] == {"key": "value"}
    assert entries["beta"].approot == outside
    assert entries["beta"].outside_root is True
    assert entries["beta"].raw["extra"] == 42


def test_missing_or_relative_approot_is_outside_root(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    text = """
no_approot:
    docroot: web
relative:
    approot: projects/relative
"""

    entries = parse_registry_yaml(text, projects_root)

    assert entries["no_approot"].approot is None
    assert entries["no_approot"].outside_root is True
    assert entries["relative"].approot == Path("projects/relative")
    assert entries["relative"].outside_root is True


def test_non_mapping_entries_are_skipped(tmp_path: Path) -> None:
    text = """
alpha:
    approot: /tmp/alpha
invalid: just-a-string
also_invalid:
    - one
    - two
"""

    entries = parse_registry_yaml(text, tmp_path / "projects")

    assert set(entries) == {"alpha"}


async def test_invalid_yaml_uses_fallback(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    host_dir = tmp_path / "host-config"
    host_dir.mkdir()
    (host_dir / "project_list.yaml").write_text("alpha: [unclosed", encoding="utf-8")
    calls = 0

    async def fallback() -> dict[str, RegistryEntry]:
        nonlocal calls
        calls += 1
        return {"fallback": make_entry("fallback", projects_root / "fallback")}

    registry = ProjectRegistry(make_settings(tmp_path, projects_root), fallback_loader=fallback)

    snapshot = await registry.refresh()

    assert calls == 1
    assert set(snapshot) == {"fallback"}
    assert registry.snapshot()["fallback"].name == "fallback"


@pytest.mark.parametrize("content", ["", "{}\n", "# only a comment\n"])
async def test_empty_registry_does_not_use_fallback(tmp_path: Path, content: str) -> None:
    projects_root = tmp_path / "projects"
    host_dir = tmp_path / "host-config"
    host_dir.mkdir()
    (host_dir / "project_list.yaml").write_text(content, encoding="utf-8")
    calls = 0

    async def fallback() -> dict[str, RegistryEntry]:
        nonlocal calls
        calls += 1
        return {"fallback": make_entry("fallback", projects_root / "fallback")}

    registry = ProjectRegistry(make_settings(tmp_path, projects_root), fallback_loader=fallback)

    snapshot = await registry.refresh()

    assert calls == 0
    assert snapshot == {}


def test_parse_ddev_list_json_tolerates_missing_and_unknown_fields(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    payload = json.dumps(
        [
            {"name": "alpha", "approot": str(projects_root / "alpha"), "type": "php"},
            {"name": "beta"},
            {"approot": str(projects_root / "nameless")},
            {"name": ""},
            {"name": 123},
            "not-a-mapping",
            {
                "name": "gamma",
                "approot": "relative/path",
                "docroot": "",
                "unknown": {"a": 1},
            },
        ]
    )

    entries = parse_ddev_list_json(payload, projects_root)

    assert set(entries) == {"alpha", "beta", "gamma"}
    assert entries["alpha"].approot == projects_root / "alpha"
    assert entries["alpha"].outside_root is False
    assert entries["beta"].approot is None
    assert entries["beta"].outside_root is True
    assert entries["gamma"].approot == Path("relative/path")
    assert entries["gamma"].outside_root is True
    assert entries["gamma"].docroot is None
    assert entries["gamma"].raw["unknown"] == {"a": 1}


def test_parse_ddev_list_json_accepts_wrapped_payload(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    payload = json.dumps(
        {
            "level": "info",
            "raw": [{"name": "alpha", "approot": str(projects_root / "alpha")}],
        }
    )

    entries = parse_ddev_list_json(payload, projects_root)

    assert set(entries) == {"alpha"}
    assert entries["alpha"].outside_root is False


async def test_snapshot_is_a_copy_and_entries_are_frozen(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    host_dir = tmp_path / "host-config"
    host_dir.mkdir()
    entry_folder = projects_root / "alpha"
    (host_dir / "project_list.yaml").write_text(
        f"alpha:\n    approot: {entry_folder}\n",
        encoding="utf-8",
    )
    registry = ProjectRegistry(make_settings(tmp_path, projects_root))

    refreshed = await registry.refresh()
    refreshed.pop("alpha")
    assert set(registry.snapshot()) == {"alpha"}

    copy = registry.snapshot()
    copy.clear()
    assert set(registry.snapshot()) == {"alpha"}

    entry = registry.snapshot()["alpha"]
    with pytest.raises(FrozenInstanceError):
        entry.name = "changed"  # type: ignore[misc]
