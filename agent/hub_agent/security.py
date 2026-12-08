"""Authentication, closed-list and project-target validation (SPECS §5.3).

The token file is re-read on every request so a rotation is picked up without
restarting the agent. :func:`validate_read_target` (used by the log route) and
:func:`validate_action_target` (used by the action routes) share the same name,
registry, ``self`` and ``outside_root`` refusals: unknown or malformed names are
404, the hub itself and out-of-root entries are 403. Actions additionally apply
the optional ``HUB_AGENT_ALLOWED_PROJECTS`` allowlist. Nothing here launches a
process; the runner is in ``ddev_runner.py``.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Mapping
from pathlib import Path

from fastapi import Request

from hub_agent.config import AgentSettings
from hub_agent.registry import RegistryEntry

TOKEN_HEADER = "X-Hub-Agent-Token"
PROJECT_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$")


class AgentUnauthorized(Exception):
    """Raised when a request does not carry the expected agent token."""


class ActionNotFound(Exception):
    """The target is malformed or absent from the current registry (404)."""

    code = "agent.project_not_found"
    message = "project not found"


class ActionForbidden(Exception):
    """The target is the hub, out of root or outside the allowlist (403)."""

    code = "agent.project_forbidden"
    message = "project forbidden"


class ProjectBusy(Exception):
    """Another action is already running for this project (409)."""

    code = "agent.project_busy"
    message = "project busy"


def read_expected_token(path: Path) -> str:
    """Read the current token, tolerating a missing or non-ASCII file."""
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def require_agent_token(request: Request) -> None:
    """Reject requests without a valid ``X-Hub-Agent-Token`` header."""
    settings: AgentSettings = request.app.state.settings
    provided = request.headers.get(TOKEN_HEADER, "")
    expected = read_expected_token(settings.token_file)
    if (
        not provided
        or not expected
        or not secrets.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))
    ):
        raise AgentUnauthorized()


def is_valid_project_name(name: str) -> bool:
    """Return ``True`` when ``name`` matches the closed project-name regex."""
    return PROJECT_NAME_RE.fullmatch(name) is not None


def is_self_project(settings: AgentSettings, name: str) -> bool:
    """The hub itself can never be acted on."""
    return name == settings.site_name


def is_action_allowed(settings: AgentSettings, name: str) -> bool:
    """Validate a name and apply the optional allowlist from the environment.

    Kept for compatibility; the action routes use
    :func:`validate_action_target`, which additionally requires the entry to be
    present in the registry.
    """
    if not is_valid_project_name(name) or is_self_project(settings, name):
        return False
    return settings.allowed_projects is None or name in settings.allowed_projects


def validate_read_target(
    settings: AgentSettings,
    registry: Mapping[str, RegistryEntry],
    name: str,
) -> RegistryEntry:
    """Resolve a read target, or raise the matching stable error.

    Reads share the action name/registry/``self``/``outside_root`` refusals: an
    unknown or malformed name is a 404, the hub itself and ``outside_root``
    entries are a 403. The optional ``HUB_AGENT_ALLOWED_PROJECTS`` list is
    **not** applied here; it restricts actions only.
    """
    if not is_valid_project_name(name):
        raise ActionNotFound()
    entry = registry.get(name)
    if entry is None:
        raise ActionNotFound()
    if is_self_project(settings, name):
        raise ActionForbidden()
    if entry.outside_root:
        raise ActionForbidden()
    return entry


def validate_action_target(
    settings: AgentSettings,
    registry: Mapping[str, RegistryEntry],
    name: str,
) -> RegistryEntry:
    """Resolve an action target, or raise the matching stable error.

    Order matters: the name and registry presence are checked first so an
    unknown project is a 404, then the hub itself, the ``outside_root`` flag and
    the optional allowlist produce a 403. The registry entry is returned only
    when every check passes.
    """
    entry = validate_read_target(settings, registry, name)
    if settings.allowed_projects is not None and name not in settings.allowed_projects:
        raise ActionForbidden()
    return entry
