"""Watcher integration tests for :class:`ProjectRegistry`.

The watch directory is ``tmp_path`` and the fallback loader is a fake, so no
Docker daemon and no ddev CLI are ever touched.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from hub_agent.config import AgentSettings
from hub_agent.registry import ProjectRegistry, RegistryEntry, RegistrySnapshot


def make_settings(host_dir: Path, projects_root: Path) -> AgentSettings:
    return AgentSettings(
        projects_root=projects_root,
        host_config_dir=host_dir,
    )


def registry_text(name: str, approot: Path) -> str:
    return f"{name}:\n    approot: {approot}\n    type: php\n"


async def test_watcher_refreshes_registry_and_calls_on_change(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    host_dir = tmp_path / "host-config"
    host_dir.mkdir()
    registry_file = host_dir / "project_list.yaml"
    registry_file.write_text(registry_text("alpha", projects_root / "alpha"), encoding="utf-8")

    registry = ProjectRegistry(
        make_settings(host_dir, projects_root),
        watch_dir=host_dir,
    )
    changed = asyncio.Event()
    seen: list[dict[str, RegistryEntry]] = []

    async def on_change(snapshot: RegistrySnapshot) -> None:
        seen.append(dict(snapshot))
        changed.set()

    registry.on_change = on_change
    try:
        registry.start()
        await asyncio.sleep(0.3)
        registry_file.write_text(
            registry_text("beta", projects_root / "beta"),
            encoding="utf-8",
        )
        await asyncio.wait_for(changed.wait(), timeout=3)
    finally:
        registry.stop()
        await registry.wait_closed()

    assert seen, "on_change was never called"
    assert "beta" in seen[-1]
    assert "beta" in registry.snapshot()


async def test_unreadable_registry_uses_fallback_loader(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    host_dir = tmp_path / "host-config"
    host_dir.mkdir()
    (host_dir / "project_list.yaml").mkdir()

    async def fallback() -> dict[str, RegistryEntry]:
        return {
            "from-fallback": RegistryEntry(
                name="from-fallback",
                approot=projects_root / "from-fallback",
                docroot=None,
                type=None,
                outside_root=False,
                raw={},
            )
        }

    registry = ProjectRegistry(
        make_settings(host_dir, projects_root),
        fallback_loader=fallback,
    )

    snapshot = await registry.refresh()

    assert set(snapshot) == {"from-fallback"}
    assert snapshot["from-fallback"].name == "from-fallback"
