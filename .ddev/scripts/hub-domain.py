#!/usr/bin/env python3
"""Add or remove a public FQDN in .ddev/config.local.yaml."""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

CONFIG_PATH = Path("/var/www/html/.ddev/config.local.yaml")
LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


def usage() -> None:
    print("Usage: hub-domain.py add <fqdn> | remove <fqdn>", file=sys.stderr)


def validate_fqdn(value: str) -> str:
    if not value or len(value) > 253 or value.endswith("."):
        raise ValueError("invalid FQDN")
    labels = value.split(".")
    if len(labels) < 2 or not all(LABEL_RE.fullmatch(label) for label in labels):
        raise ValueError("invalid FQDN")
    if not any(char.isalpha() for char in value):
        raise ValueError("invalid FQDN")
    return value.lower()


def load_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    data = yaml.safe_load(text)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return data


def get_fqdns(data: dict[str, Any]) -> list[str]:
    value = data.get("additional_fqdns", [])
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError("additional_fqdns must be a list of strings")
    return value


def unique_sorted(entries: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for entry in entries:
        key = entry.lower()
        if key not in seen:
            seen.add(key)
            result.append(entry)
    return sorted(result, key=str.lower)


def write_config(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(data, sort_keys=False, default_flow_style=False, allow_unicode=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, tmp_name = tempfile.mkstemp(prefix=".config.local.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def main(argv: list[str]) -> int:
    if len(argv) == 1 and argv[0] in {"-h", "--help"}:
        usage()
        return 0
    if len(argv) != 2 or argv[0] not in {"add", "remove"}:
        usage()
        return 2

    action, raw_fqdn = argv
    try:
        fqdn = validate_fqdn(raw_fqdn)
    except ValueError as error:
        print(f"hub-domain: {error}: {raw_fqdn!r}", file=sys.stderr)
        return 2

    try:
        data = load_config(CONFIG_PATH)
        entries = get_fqdns(data)
        current = unique_sorted(entries)

        if action == "add":
            if fqdn in {entry.lower() for entry in current}:
                print(f"unchanged: {fqdn}")
                return 0
            updated = unique_sorted([*current, fqdn])
            data["additional_fqdns"] = updated
            write_config(CONFIG_PATH, data)
            print(f"added: {fqdn}")
            return 0

        updated = [entry for entry in current if entry.lower() != fqdn]
        removed = len(updated) != len(current)
        empty_key = not updated and "additional_fqdns" in data
        if not removed and not empty_key:
            print(f"absent: {fqdn}")
            return 0
        if updated:
            data["additional_fqdns"] = updated
        else:
            data.pop("additional_fqdns", None)
        if data:
            write_config(CONFIG_PATH, data)
        elif CONFIG_PATH.exists():
            CONFIG_PATH.unlink()
        print(f"removed: {fqdn}" if removed else f"absent: {fqdn}")
        return 0
    except (OSError, ValueError, yaml.YAMLError) as error:
        print(f"hub-domain: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
