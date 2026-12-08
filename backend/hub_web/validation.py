"""Shared validation rules for values that also cross the agent boundary.

The web backend rejects malformed project names before they reach the agent,
and the agent applies the same rule in ``hub_agent.security``. Both patterns
must stay byte-for-byte identical; ``backend/tests/test_validation.py`` reads the
agent source and fails when either side changes independently.
"""

from __future__ import annotations

import re

# Must remain identical to ``hub_agent.security.PROJECT_NAME_RE``.
PROJECT_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$")


def is_valid_project_name(name: str) -> bool:
    """Return ``True`` when ``name`` matches the closed project-name regex."""
    return PROJECT_NAME_RE.fullmatch(name) is not None
