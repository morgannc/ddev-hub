"""CMS detection from ``composer.lock`` and WordPress ``version.php``."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from hub_agent.models import ProjectState

from .common import _as_mapping, _as_str, _read_confined

_CMS_PACKAGES: tuple[tuple[str, str], ...] = (
    ("drupal/core-recommended", "Drupal"),
    ("drupal/core", "Drupal"),
    ("laravel/framework", "Laravel"),
)
_WORDPRESS_VERSION_RE = re.compile(r"""\$wp_version\s*=\s*['"]([^'"]+)""")


@dataclass(frozen=True, slots=True)
class CmsInfo:
    """CMS name and version detected from the project files (SPECS §5.4.6)."""

    name: str = ""
    version: str = ""


def _clean_version(value: str) -> str:
    """Strip the optional Composer ``v`` prefix from a version string."""
    version = value.strip()
    if len(version) > 1 and version[0] in "vV" and version[1].isdigit():
        return version[1:]
    return version


def _composer_versions(payload: Mapping[str, object]) -> dict[str, str]:
    versions: dict[str, str] = {}
    for key in ("packages", "packages-dev"):
        block = payload.get(key)
        if isinstance(block, str) or not isinstance(block, Sequence):
            continue
        for item in block:
            package = _as_mapping(item)
            name = _as_str(package.get("name"))
            if name and name not in versions:
                versions[name] = _as_str(package.get("version"))
    return versions


def _wordpress_info(approot: Path, docroot: str) -> CmsInfo:
    candidates = [approot / "wp-includes" / "version.php"]
    if docroot:
        candidates.insert(0, approot / docroot / "wp-includes" / "version.php")
    for candidate in candidates:
        text = _read_confined(candidate, approot)
        if text is None:
            continue
        match = _WORDPRESS_VERSION_RE.search(text)
        if match:
            return CmsInfo(name="WordPress", version=match.group(1).strip())
    return CmsInfo()


def read_cms_info(approot: Path, docroot: str = "") -> CmsInfo:
    """Detect the CMS and its version from ``composer.lock`` or WordPress.

    ``composer.lock`` is checked first (Drupal recommended, Drupal core,
    Laravel, in that order), then ``wp-includes/version.php`` under the
    approot and the DDEV docroot. Missing, unreadable or invalid files yield
    ``CmsInfo("", "")``; this function never raises.
    """
    try:
        text = _read_confined(approot / "composer.lock", approot)
        if text is not None:
            try:
                payload: object = json.loads(text)
            except json.JSONDecodeError:
                payload = None
            if isinstance(payload, Mapping):
                versions = _composer_versions(payload)
                for package, name in _CMS_PACKAGES:
                    if package in versions:
                        return CmsInfo(name=name, version=_clean_version(versions[package]))
        return _wordpress_info(approot, docroot)
    except Exception:
        return CmsInfo()


def apply_cms(state: ProjectState, cms: CmsInfo) -> ProjectState:
    """Apply a detected CMS to ``state``."""
    return state.model_copy(update={"cms": cms.name, "cms_version": cms.version})
