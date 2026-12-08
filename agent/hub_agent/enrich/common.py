"""Small, dependency-free helpers shared by the enrichment modules."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _as_optional_str(value: object) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _as_mapping(value: object) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    return {}


def _as_str_sequence(value: object) -> list[str]:
    if isinstance(value, str) or not isinstance(value, Sequence):
        return []
    return [item for item in value if isinstance(item, str)]


def _prefer(new: str, old: str) -> str:
    return new if new else old


def _database_string(db_type: object, db_version: object) -> str:
    type_text = _as_str(db_type).strip()
    version_text = _as_str(db_version).strip()
    if type_text and version_text:
        return f"{type_text} {version_text}"
    return type_text or version_text


def _read_confined(path: Path, root: Path) -> str | None:
    """Read ``path`` only when its real path stays inside ``root``.

    Resolving the path rejects symlinks that escape the project approot, and
    the caller only ever targets the well-known names of SPECS §5.4.6.
    """
    try:
        resolved_root = root.resolve(strict=False)
        resolved = path.resolve(strict=False)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_relative_to(resolved_root):
        return None
    try:
        return resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
