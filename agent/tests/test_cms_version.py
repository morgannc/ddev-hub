"""Unit tests for CMS version detection.

Everything runs against temporary directories and checked-in fixtures: no
Docker, no ``ddev`` and no access outside the test tree.
"""

from __future__ import annotations

import os
from pathlib import Path

from hub_agent.enrich import CmsInfo, apply_cms, read_cms_info
from hub_agent.models import ProjectState

FIXTURES = Path(__file__).parent / "fixtures"


def make_approot(tmp_path: Path, name: str = "demo") -> Path:
    path = tmp_path / "projects" / name
    path.mkdir(parents=True)
    return path


def write_composer(approot: Path, fixture: str) -> None:
    (approot / "composer.lock").write_text(
        (FIXTURES / "composer" / fixture).read_text(encoding="utf-8"),
        encoding="utf-8",
    )


def write_wordpress(approot: Path, subdir: str = "") -> Path:
    base = approot / subdir if subdir else approot
    target = base / "wp-includes" / "version.php"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        (FIXTURES / "wordpress" / "version.php").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    return target


def test_drupal_core_recommended_wins_over_core(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    write_composer(approot, "drupal.json")

    assert read_cms_info(approot) == CmsInfo(name="Drupal", version="11.0.1")


def test_laravel_framework_is_detected(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    write_composer(approot, "laravel.json")

    assert read_cms_info(approot) == CmsInfo(name="Laravel", version="11.31.0")


def test_wordpress_version_at_approot(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    write_wordpress(approot)

    assert read_cms_info(approot) == CmsInfo(name="WordPress", version="6.7.1")


def test_wordpress_version_under_docroot(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    write_wordpress(approot, "web")

    assert read_cms_info(approot, "web") == CmsInfo(name="WordPress", version="6.7.1")
    assert read_cms_info(approot) == CmsInfo()


def test_composer_without_cms_falls_back_to_wordpress(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    (approot / "composer.lock").write_text('{"packages": []}', encoding="utf-8")
    write_wordpress(approot)

    assert read_cms_info(approot) == CmsInfo(name="WordPress", version="6.7.1")


def test_absent_files_yield_empty_info(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)

    assert read_cms_info(approot) == CmsInfo()
    assert read_cms_info(tmp_path / "missing") == CmsInfo()


def test_invalid_composer_json_yields_empty_info(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    (approot / "composer.lock").write_text("{not json", encoding="utf-8")

    assert read_cms_info(approot) == CmsInfo()


def test_symlink_escaping_approot_is_ignored(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "composer.lock").write_text(
        (FIXTURES / "composer" / "drupal.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    os.symlink(outside / "composer.lock", approot / "composer.lock")

    assert read_cms_info(approot) == CmsInfo()


def test_symlink_inside_approot_is_read(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    real = approot / "real-composer.lock"
    real.write_text(
        (FIXTURES / "composer" / "laravel.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    os.symlink(real, approot / "composer.lock")

    assert read_cms_info(approot) == CmsInfo(name="Laravel", version="11.31.0")


def test_apply_cms_updates_only_cms_fields() -> None:
    state = ProjectState(
        name="demo",
        status="running",
        branch="main",
        php_version="8.4",
    )

    enriched = apply_cms(state, CmsInfo(name="Drupal", version="11.0.1"))

    assert enriched.cms == "Drupal"
    assert enriched.cms_version == "11.0.1"
    assert enriched.branch == "main"
    assert enriched.php_version == "8.4"
