"""Unit tests for the action-target validation (SPECS §5.3).

No Docker, ddev CLI or registry file is touched: entries are built in memory
and settings are explicit.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from hub_agent.config import AgentSettings
from hub_agent.registry import RegistryEntry
from hub_agent.security import (
    ActionForbidden,
    ActionNotFound,
    is_action_allowed,
    is_self_project,
    is_valid_project_name,
    validate_action_target,
    validate_read_target,
)


def make_settings(
    *,
    allowed_projects: frozenset[str] | None = None,
    site_name: str = "ddev-hub",
) -> AgentSettings:
    return AgentSettings(site_name=site_name, allowed_projects=allowed_projects)


def make_entry(
    name: str,
    *,
    outside_root: bool = False,
    approot: Path | None = None,
) -> RegistryEntry:
    return RegistryEntry(
        name=name,
        approot=approot if approot is not None else Path("/home") / name,
        docroot=None,
        type="php",
        outside_root=outside_root,
        raw={},
    )


def make_registry(*names: str) -> dict[str, RegistryEntry]:
    return {name: make_entry(name) for name in names}


@pytest.mark.parametrize(
    "name",
    ["a", "alpha", "a-b_c", "A1", "a" * 63, "9foo"],
)
def test_valid_project_names(name: str) -> None:
    assert is_valid_project_name(name) is True


@pytest.mark.parametrize(
    "name",
    [
        "",
        "-leading",
        "_leading",
        "bad/name",
        "bad name",
        "bad.name",
        "a" * 64,
        "é",
        "a\nb",
    ],
)
def test_invalid_project_names(name: str) -> None:
    assert is_valid_project_name(name) is False


def test_self_project_and_action_allowed_helpers_are_preserved() -> None:
    settings = make_settings(allowed_projects=frozenset({"hub-e2e"}))

    assert is_self_project(settings, "ddev-hub") is True
    assert is_self_project(settings, "alpha") is False
    assert is_action_allowed(settings, "hub-e2e") is True
    assert is_action_allowed(settings, "audit") is False
    assert is_action_allowed(settings, "ddev-hub") is False
    assert is_action_allowed(settings, "bad/name") is False


def test_unknown_project_is_not_found() -> None:
    settings = make_settings()
    registry = make_registry("alpha")

    with pytest.raises(ActionNotFound):
        validate_action_target(settings, registry, "ghost")


def test_invalid_name_is_not_found_even_when_present() -> None:
    settings = make_settings()
    registry: Mapping[str, RegistryEntry] = {"bad/name": make_entry("bad/name")}

    with pytest.raises(ActionNotFound):
        validate_action_target(settings, registry, "bad/name")


def test_self_project_is_forbidden() -> None:
    settings = make_settings()
    registry = make_registry("ddev-hub", "alpha")

    with pytest.raises(ActionForbidden):
        validate_action_target(settings, registry, "ddev-hub")


def test_custom_site_name_is_forbidden() -> None:
    settings = make_settings(site_name="hub")
    registry = make_registry("hub")

    with pytest.raises(ActionForbidden):
        validate_action_target(settings, registry, "hub")


def test_outside_root_is_forbidden() -> None:
    settings = make_settings()
    registry = {"outside": make_entry("outside", outside_root=True)}

    with pytest.raises(ActionForbidden):
        validate_action_target(settings, registry, "outside")


def test_allowlist_rejects_unknown_and_accepts_listed() -> None:
    settings = make_settings(allowed_projects=frozenset({"hub-e2e"}))
    registry = make_registry("hub-e2e", "audit")

    with pytest.raises(ActionForbidden):
        validate_action_target(settings, registry, "audit")

    entry = validate_action_target(settings, registry, "hub-e2e")
    assert entry.name == "hub-e2e"


def test_empty_allowlist_allows_every_project_except_self() -> None:
    settings = make_settings(allowed_projects=None)
    registry = make_registry("ddev-hub", "alpha", "beta")

    assert validate_action_target(settings, registry, "alpha").name == "alpha"
    assert validate_action_target(settings, registry, "beta").name == "beta"
    with pytest.raises(ActionForbidden):
        validate_action_target(settings, registry, "ddev-hub")


def test_returns_the_registry_entry() -> None:
    settings = make_settings()
    entry = make_entry("alpha")
    registry = {"alpha": entry}

    assert validate_action_target(settings, registry, "alpha") is entry


def test_error_messages_and_codes_are_stable() -> None:
    assert ActionNotFound.code == "agent.project_not_found"
    assert ActionNotFound.message == "project not found"
    assert ActionForbidden.code == "agent.project_forbidden"
    assert ActionForbidden.message == "project forbidden"


def test_read_unknown_project_is_not_found() -> None:
    settings = make_settings()
    registry = make_registry("alpha")

    with pytest.raises(ActionNotFound):
        validate_read_target(settings, registry, "ghost")


def test_read_invalid_name_is_not_found() -> None:
    settings = make_settings()
    registry: Mapping[str, RegistryEntry] = {"bad/name": make_entry("bad/name")}

    with pytest.raises(ActionNotFound):
        validate_read_target(settings, registry, "bad/name")


def test_read_self_project_is_forbidden() -> None:
    settings = make_settings()
    registry = make_registry("ddev-hub", "alpha")

    with pytest.raises(ActionForbidden):
        validate_read_target(settings, registry, "ddev-hub")


def test_read_outside_root_is_forbidden() -> None:
    settings = make_settings()
    registry = {"outside": make_entry("outside", outside_root=True)}

    with pytest.raises(ActionForbidden):
        validate_read_target(settings, registry, "outside")


def test_read_ignores_the_action_allowlist() -> None:
    settings = make_settings(allowed_projects=frozenset({"hub-e2e"}))
    registry = make_registry("hub-e2e", "audit")

    assert validate_read_target(settings, registry, "audit").name == "audit"


def test_read_returns_the_registry_entry() -> None:
    settings = make_settings()
    entry = make_entry("alpha")
    registry = {"alpha": entry}

    assert validate_read_target(settings, registry, "alpha") is entry
