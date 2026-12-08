"""Describe and ``.ddev/config.yaml`` parsing plus field application."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Protocol
from urllib.parse import urlsplit

import yaml

from hub_agent.config import AgentSettings
from hub_agent.models import ProjectState, ServiceState
from hub_agent.registry import RegistryEntry

from .common import (
    _as_mapping,
    _as_optional_str,
    _as_str,
    _as_str_sequence,
    _database_string,
    _prefer,
)
from .exceptions import ConfigError, DescribeError

DESCRIBE_TIMEOUT_SECONDS = 30.0
CONFIG_RELATIVE_PATH = Path(".ddev") / "config.yaml"

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def _database_from_config(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    block = _as_mapping(value)
    if not block:
        return ""
    return _database_string(block.get("type"), block.get("version"))


def _url_host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _dedupe_urls(candidates: Sequence[object]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in candidates:
        url = _as_optional_str(item)
        if url is None or url in seen:
            continue
        seen.add(url)
        ordered.append(url)
    return ordered


def _prefer_public_urls(urls: list[str]) -> list[str]:
    """Drop unusable loopback URLs only when a remote-friendly URL exists."""
    public = [url for url in urls if _url_host(url) not in _LOOPBACK_HOSTS]
    return public if public else urls


def _service_ports(block: Mapping[str, object]) -> list[str]:
    mapping = block.get("host_ports_mapping")
    if isinstance(mapping, str) or not isinstance(mapping, Sequence):
        return []
    ports: list[str] = []
    for item in mapping:
        entry = _as_mapping(item)
        exposed = _as_str(entry.get("exposed_port"))
        host = _as_str(entry.get("host_port"))
        if exposed and host:
            ports.append(f"{exposed}:{host}")
    return ports


class DescribeRunner(Protocol):
    """Runs ``ddev describe -j`` for one project approot."""

    async def run(self, approot: Path) -> str: ...


class DefaultDescribeRunner:
    """Read-only describe runner using ``asyncio.create_subprocess_exec``."""

    def __init__(
        self,
        settings: AgentSettings,
        timeout: float = DESCRIBE_TIMEOUT_SECONDS,
    ) -> None:
        self._settings = settings
        self._timeout = timeout

    async def run(self, approot: Path) -> str:
        process: asyncio.subprocess.Process | None = None
        try:
            process = await asyncio.create_subprocess_exec(
                self._settings.ddev_binary,
                "describe",
                "-j",
                cwd=str(approot),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=self._timeout,
            )
        except TimeoutError as exc:
            if process is not None:
                with suppress(ProcessLookupError):
                    process.kill()
                with suppress(ProcessLookupError):
                    await process.wait()
            raise DescribeError("ddev describe timed out") from exc
        except OSError as exc:
            raise DescribeError(f"ddev describe failed to start ({type(exc).__name__})") from exc

        if process.returncode != 0:
            detail = stderr.decode("utf-8", "replace").strip()[:200]
            raise DescribeError(f"ddev describe exited {process.returncode}: {detail}")
        return stdout.decode("utf-8", "replace")


def parse_describe_json(text: str) -> Mapping[str, object]:
    """Parse ``ddev describe -j`` output, accepting the ``{"raw": {...}}`` wrapper."""
    try:
        loaded: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DescribeError("invalid describe JSON") from exc

    if isinstance(loaded, Mapping) and "raw" in loaded:
        loaded = loaded["raw"]
    if not isinstance(loaded, Mapping):
        raise DescribeError("describe payload must be a mapping")
    return loaded


@dataclass(frozen=True, slots=True)
class DescribeFields:
    """Normalised subset of a ``ddev describe`` payload."""

    type: str = ""
    docroot: str = ""
    php_version: str = ""
    webserver: str = ""
    database: str = ""
    urls: tuple[str, ...] = ()
    mailpit_url: str | None = None
    services: tuple[ServiceState, ...] = ()
    router_status: str | None = None
    raw: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))


def _describe_services(raw: Mapping[str, object]) -> tuple[ServiceState, ...]:
    services_map = _as_mapping(raw.get("services"))
    described: list[ServiceState] = []
    for name in sorted(services_map):
        block = _as_mapping(services_map[name])
        url = (
            None
            if name == "web"
            else _as_optional_str(block.get("https_url") or block.get("http_url"))
        )
        described.append(
            ServiceState(
                name=name,
                service=name,
                status=_as_str(block.get("status")),
                health=None,
                url=url,
                ports=_service_ports(block),
            )
        )
    return tuple(described)


def fields_from_describe(raw: Mapping[str, object]) -> DescribeFields:
    """Extract the fields the hub exposes from a raw describe mapping."""
    primary_urls = [
        raw.get("httpsurl"),
        raw.get("httpurl"),
        *_as_str_sequence(raw.get("urls")),
    ]
    urls = _prefer_public_urls(_dedupe_urls(primary_urls))
    mailpit = _as_optional_str(raw.get("mailpit_https_url")) or _as_optional_str(
        raw.get("mailpit_url")
    )
    return DescribeFields(
        type=_as_str(raw.get("type")),
        docroot=_as_str(raw.get("docroot")),
        php_version=_as_str(raw.get("php_version")),
        webserver=_as_str(raw.get("webserver_type")),
        database=_database_string(raw.get("database_type"), raw.get("database_version")),
        urls=tuple(urls),
        mailpit_url=mailpit,
        services=_describe_services(raw),
        router_status=_as_optional_str(raw.get("router_status")),
        raw=MappingProxyType(dict(raw)),
    )


@dataclass(frozen=True, slots=True)
class ConfigFields:
    """Static information read from ``.ddev/config.yaml``."""

    type: str = ""
    docroot: str = ""
    php_version: str = ""
    webserver: str = ""
    database: str = ""
    nodejs_version: str = ""
    router_disabled: bool = False
    raw: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))


def parse_project_config(text: str) -> ConfigFields:
    """Parse ``.ddev/config.yaml``; tolerate missing fields, reject bad YAML."""
    try:
        loaded: object = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError("invalid project config YAML") from exc

    if loaded is None:
        return ConfigFields()
    if not isinstance(loaded, Mapping):
        raise ConfigError("project config must be a mapping")

    return ConfigFields(
        type=_as_str(loaded.get("type")),
        docroot=_as_str(loaded.get("docroot")),
        php_version=_as_str(loaded.get("php_version")),
        webserver=_as_str(loaded.get("webserver_type")) or _as_str(loaded.get("webserver")),
        database=_database_from_config(loaded.get("database")),
        nodejs_version=_as_str(loaded.get("nodejs_version")),
        router_disabled=loaded.get("router_disabled") is True,
        raw=MappingProxyType(dict(loaded)),
    )


def read_project_config(entry: RegistryEntry) -> ConfigFields | None:
    """Read ``entry.approot/.ddev/config.yaml``; ``None`` when absent or invalid."""
    approot = entry.approot
    if approot is None:
        return None
    path = approot / CONFIG_RELATIVE_PATH
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        return parse_project_config(text)
    except ConfigError:
        return None


def _merge_services(
    existing: Sequence[ServiceState],
    described: Sequence[ServiceState],
) -> list[ServiceState]:
    merged: dict[str, ServiceState] = {}
    for service in existing:
        merged[service.service or service.name] = service
    for service in described:
        key = service.service or service.name
        current = merged.get(key)
        if current is None:
            merged[key] = service
            continue
        merged[key] = current.model_copy(
            update={
                "status": service.status or current.status,
                "health": current.health,
                "url": service.url if service.url is not None else current.url,
                "ports": list(service.ports) if service.ports else list(current.ports),
            }
        )
    return sorted(merged.values(), key=lambda item: (item.service or item.name, item.name))


def apply_describe(state: ProjectState, fields: DescribeFields) -> ProjectState:
    """Merge describe fields into ``state`` without touching status or metrics."""
    return state.model_copy(
        update={
            "type": _prefer(fields.type, state.type),
            "docroot": _prefer(fields.docroot, state.docroot),
            "php_version": _prefer(fields.php_version, state.php_version),
            "webserver": _prefer(fields.webserver, state.webserver),
            "database": _prefer(fields.database, state.database),
            "urls": list(fields.urls) if fields.urls else list(state.urls),
            "mailpit_url": fields.mailpit_url
            if fields.mailpit_url is not None
            else state.mailpit_url,
            "services": _merge_services(state.services, fields.services),
        }
    )


def apply_config(state: ProjectState, fields: ConfigFields) -> ProjectState:
    """Merge static config fields into ``state`` without touching URLs or services."""
    return state.model_copy(
        update={
            "type": _prefer(fields.type, state.type),
            "docroot": _prefer(fields.docroot, state.docroot),
            "php_version": _prefer(fields.php_version, state.php_version),
            "webserver": _prefer(fields.webserver, state.webserver),
            "database": _prefer(fields.database, state.database),
        }
    )
