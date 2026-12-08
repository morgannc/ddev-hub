"""Contract test: the backend and agent share one project-name regex.

The web backend cannot import the agent package at runtime (separate
component), so this test reads ``agent/hub_agent/security.py`` and extracts the
pattern with ``ast``. It fails as soon as either definition changes alone.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from hub_web.validation import PROJECT_NAME_RE, is_valid_project_name

AGENT_SECURITY = Path(__file__).resolve().parents[2] / "agent" / "hub_agent" / "security.py"

SAMPLES = [
    "demo",
    "hub-e2e",
    "a",
    "A_1-b",
    "a" * 63,
    "",
    "-leading-dash",
    "_leading-underscore",
    "a" * 64,
    "with space",
    "acc\u00e9nt",
]


def agent_project_name_pattern() -> str:
    """Return the pattern string assigned to ``PROJECT_NAME_RE`` in the agent."""
    tree = ast.parse(AGENT_SECURITY.read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets: list[ast.expr] = (
            list(node.targets) if isinstance(node, ast.Assign) else [node.target]
        )
        if not any(
            isinstance(target, ast.Name) and target.id == "PROJECT_NAME_RE" for target in targets
        ):
            continue
        call = node.value
        assert isinstance(call, ast.Call), "PROJECT_NAME_RE must be a re.compile() call"
        assert isinstance(call.func, ast.Attribute) and call.func.attr == "compile"
        assert len(call.args) == 1
        pattern = ast.literal_eval(call.args[0])
        assert isinstance(pattern, str)
        return pattern
    raise AssertionError(f"PROJECT_NAME_RE not found in {AGENT_SECURITY}")


def test_backend_pattern_matches_agent() -> None:
    assert PROJECT_NAME_RE.pattern == agent_project_name_pattern()


@pytest.mark.parametrize("name", SAMPLES)
def test_sample_names_match_in_both_components(name: str) -> None:
    agent_pattern = agent_project_name_pattern()
    assert is_valid_project_name(name) == (re.fullmatch(agent_pattern, name) is not None), name
