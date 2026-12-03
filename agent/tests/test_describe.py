"""Unit tests for project enrichment.

No test runs the real ``ddev`` CLI or talks to Docker: describe output comes
from fixtures, the runner is a fake and config files are temporary. This keeps
the suite hermetic (SPECS §9).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hub_agent.config import AgentSettings
from hub_agent.enrich import (
    ConfigError,
    ConfigFields,
    DescribeError,
    EnrichmentService,
    apply_config,
    apply_describe,
    fields_from_describe,
    parse_describe_json,
    parse_project_config,
    read_project_config,
)
from hub_agent.models import ProjectState, ServiceState
from hub_agent.registry import RegistryEntry

FIXTURES = Path(__file__).parent / "fixtures" / "describe"


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def make_entry(
    name: str = "demo",
    approot: Path | None = None,
    *,
    outside_root: bool = False,
) -> RegistryEntry:
    return RegistryEntry(
        name=name,
        approot=approot,
        docroot=None,
        type=None,
        outside_root=outside_root,
        raw={},
    )


def make_approot(tmp_path: Path, name: str = "demo") -> Path:
    path = tmp_path / "projects" / name
    path.mkdir(parents=True)
    return path


class FakeRunner:
    """DescribeRunner double returning a fixture or raising a given error."""

    def __init__(self, text: str = "", error: Exception | None = None) -> None:
        self._text = text
        self._error = error
        self.calls = 0

    async def run(self, approot: Path) -> str:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._text


class FakeConfigReader:
    """Config reader double recording calls."""

    def __init__(self, fields: ConfigFields | None) -> None:
        self.fields = fields
        self.calls = 0

    def __call__(self, entry: RegistryEntry) -> ConfigFields | None:
        self.calls += 1
        return self.fields


class FakeClock:
    """Manually advanced monotonic clock."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_parse_describe_wrapper_unwraps_raw() -> None:
    raw = parse_describe_json(read_fixture("wrapper.json"))

    assert raw["name"] == "demo"
    assert "raw" not in raw


def test_parse_describe_accepts_bare_json() -> None:
    raw = parse_describe_json(read_fixture("raw.json"))

    assert raw["type"] == "php"
    assert raw["database_version"] == "16"


def test_parse_describe_rejects_invalid_json() -> None:
    with pytest.raises(DescribeError):
        parse_describe_json(read_fixture("invalid.json"))


@pytest.mark.parametrize("payload", ['{"raw": []}', "[1, 2]", '"text"', "null"])
def test_parse_describe_rejects_non_mapping(payload: str) -> None:
    with pytest.raises(DescribeError):
        parse_describe_json(payload)


def test_fields_from_wrapper() -> None:
    fields = fields_from_describe(parse_describe_json(read_fixture("wrapper.json")))

    assert fields.type == "drupal"
    assert fields.docroot == "web"
    assert fields.php_version == "8.3"
    assert fields.webserver == "apache-fpm"
    assert fields.database == "mariadb 11.8"
    assert fields.router_status == "healthy"
    assert fields.urls == ("https://demo.ddev.site", "http://demo.ddev.site")
    assert fields.mailpit_url == "https://demo.ddev.site:8026"


def test_fields_services_are_sorted_and_web_has_no_url() -> None:
    fields = fields_from_describe(parse_describe_json(read_fixture("wrapper.json")))

    assert [service.name for service in fields.services] == ["db", "redis", "web"]
    web = fields.services[2]
    assert web.service == "web"
    assert web.status == "running"
    assert web.url is None
    assert web.ports == ["80:32767", "443:32768"]
    db = fields.services[0]
    assert db.url is None
    assert db.ports == ["3306:32769"]
    redis = fields.services[1]
    assert redis.url == "https://redis.demo.ddev.site"


def test_fields_from_minimal_payload_never_crashes() -> None:
    fields = fields_from_describe({})

    assert fields.type == ""
    assert fields.database == ""
    assert fields.urls == ()
    assert fields.mailpit_url is None
    assert fields.services == ()
    assert fields.router_status is None


def test_mailpit_falls_back_to_plain_url() -> None:
    fields = fields_from_describe({"mailpit_url": "http://demo.ddev.site:8025"})

    assert fields.mailpit_url == "http://demo.ddev.site:8025"


def test_database_missing_version_keeps_type() -> None:
    fields = fields_from_describe({"database_type": "sqlite"})

    assert fields.database == "sqlite"


def test_parse_project_config_with_database_map() -> None:
    fields = parse_project_config(
        """
        type: drupal
        docroot: web
        php_version: "8.2"
        webserver_type: nginx-fpm
        nodejs_version: "20"
        router_disabled: true
        database:
          type: mariadb
          version: "10.11"
        """
    )

    assert fields.type == "drupal"
    assert fields.docroot == "web"
    assert fields.php_version == "8.2"
    assert fields.webserver == "nginx-fpm"
    assert fields.database == "mariadb 10.11"
    assert fields.nodejs_version == "20"
    assert fields.router_disabled is True


def test_parse_project_config_database_as_string_and_empty() -> None:
    as_string = parse_project_config('database: "mysql 8.0"')
    assert as_string.database == "mysql 8.0"

    empty = parse_project_config("")
    assert empty.type == ""
    assert empty.database == ""
    assert empty.router_disabled is False


def test_parse_project_config_accepts_plain_webserver_key() -> None:
    fields = parse_project_config("webserver: apache-fpm")

    assert fields.webserver == "apache-fpm"


@pytest.mark.parametrize("text", ["type: [unclosed", "- one\n- two"])
def test_parse_project_config_rejects_invalid_yaml(text: str) -> None:
    with pytest.raises(ConfigError):
        parse_project_config(text)


def test_read_project_config_reads_file(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    config_dir = approot / ".ddev"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text("type: php\ndocroot: public\n", encoding="utf-8")

    fields = read_project_config(make_entry(approot=approot))

    assert fields is not None
    assert fields.type == "php"
    assert fields.docroot == "public"


def test_read_project_config_absent_or_invalid_is_none(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    assert read_project_config(make_entry(approot=approot)) is None
    assert read_project_config(make_entry(approot=None)) is None

    config_dir = approot / ".ddev"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text("type: [unclosed", encoding="utf-8")
    assert read_project_config(make_entry(approot=approot)) is None


def make_state() -> ProjectState:
    return ProjectState(
        name="demo",
        approot="/projects/demo",
        status="degraded",
        self=True,
        outside_root=True,
        cpu_percent=12.5,
        memory_mb=64.0,
        disk_bytes=1024,
        type="",
        urls=["https://old.ddev.site"],
        mailpit_url="http://old.ddev.site:8025",
        services=[
            ServiceState(
                name="ddev-demo-web",
                service="web",
                status="paused",
                health="unhealthy",
            ),
            ServiceState(name="ddev-demo-db", service="db", status="running"),
            ServiceState(name="ddev-demo-solr", service="solr", status="running"),
        ],
    )


def test_apply_describe_merges_services_and_preserves_runtime_fields() -> None:
    state = make_state()
    fields = fields_from_describe(parse_describe_json(read_fixture("wrapper.json")))

    enriched = apply_describe(state, fields)

    assert enriched.status == "degraded"
    assert enriched.self is True
    assert enriched.outside_root is True
    assert enriched.cpu_percent == 12.5
    assert enriched.memory_mb == 64.0
    assert enriched.disk_bytes == 1024
    assert enriched.type == "drupal"
    assert enriched.docroot == "web"
    assert enriched.php_version == "8.3"
    assert enriched.webserver == "apache-fpm"
    assert enriched.database == "mariadb 11.8"
    assert enriched.urls == ["https://demo.ddev.site", "http://demo.ddev.site"]
    assert enriched.mailpit_url == "https://demo.ddev.site:8026"

    by_service = {service.service: service for service in enriched.services}
    assert [service.service for service in enriched.services] == ["db", "redis", "solr", "web"]
    assert by_service["web"].name == "ddev-demo-web"
    assert by_service["web"].status == "running"
    assert by_service["web"].health == "unhealthy"
    assert by_service["web"].url is None
    assert by_service["web"].ports == ["80:32767", "443:32768"]
    assert by_service["db"].name == "ddev-demo-db"
    assert by_service["db"].ports == ["3306:32769"]
    assert by_service["solr"].status == "running"
    assert by_service["redis"].url == "https://redis.demo.ddev.site"


def test_apply_config_updates_static_fields_only() -> None:
    state = make_state()
    fields = parse_project_config(
        """
        type: php
        docroot: public
        php_version: "8.2"
        webserver_type: nginx-fpm
        database:
          type: postgres
          version: "16"
        """
    )

    enriched = apply_config(state, fields)

    assert enriched.type == "php"
    assert enriched.docroot == "public"
    assert enriched.php_version == "8.2"
    assert enriched.webserver == "nginx-fpm"
    assert enriched.database == "postgres 16"
    assert enriched.urls == ["https://old.ddev.site"]
    assert enriched.mailpit_url == "http://old.ddev.site:8025"
    assert [service.name for service in enriched.services] == [
        "ddev-demo-web",
        "ddev-demo-db",
        "ddev-demo-solr",
    ]
    assert enriched.status == "degraded"
    assert enriched.cpu_percent == 12.5


async def test_enrich_running_uses_describe(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    runner = FakeRunner(read_fixture("wrapper.json"))
    reader = FakeConfigReader(None)
    service = EnrichmentService(AgentSettings(), runner=runner, config_reader=reader)
    state = ProjectState(name="demo", status="running")

    enriched = await service.enrich(make_entry(approot=approot), state)

    assert runner.calls == 1
    assert reader.calls == 0
    assert enriched.php_version == "8.3"
    assert enriched.database == "mariadb 11.8"
    assert enriched.urls == ["https://demo.ddev.site", "http://demo.ddev.site"]


async def test_enrich_stopped_uses_config_only(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    runner = FakeRunner(read_fixture("wrapper.json"))
    reader = FakeConfigReader(ConfigFields(type="php", docroot="public", database="mariadb 10.11"))
    service = EnrichmentService(AgentSettings(), runner=runner, config_reader=reader)
    state = ProjectState(name="demo", status="stopped")

    enriched = await service.enrich(make_entry(approot=approot), state)

    assert runner.calls == 0
    assert reader.calls == 1
    assert enriched.type == "php"
    assert enriched.docroot == "public"
    assert enriched.database == "mariadb 10.11"


async def test_enrich_falls_back_to_config_when_describe_fails(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    runner = FakeRunner(error=DescribeError("boom"))
    reader = FakeConfigReader(ConfigFields(type="php", php_version="8.2"))
    service = EnrichmentService(AgentSettings(), runner=runner, config_reader=reader)
    state = ProjectState(name="demo", status="running")

    enriched = await service.enrich(make_entry(approot=approot), state)

    assert runner.calls == 1
    assert reader.calls == 1
    assert enriched.type == "php"
    assert enriched.php_version == "8.2"


async def test_enrich_ttl_caches_and_force_bypasses(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    runner = FakeRunner(read_fixture("wrapper.json"))
    clock = FakeClock()
    service = EnrichmentService(
        AgentSettings(),
        runner=runner,
        config_reader=FakeConfigReader(None),
        describe_ttl_seconds=600.0,
        clock=clock,
    )
    entry = make_entry(approot=approot)
    state = ProjectState(name="demo", status="running")

    await service.enrich(entry, state)
    await service.enrich(entry, state)
    assert runner.calls == 1

    await service.enrich(entry, state, force=True)
    assert runner.calls == 2


async def test_enrich_ttl_expires_and_invalidate_refreshes(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    runner = FakeRunner(read_fixture("wrapper.json"))
    clock = FakeClock()
    service = EnrichmentService(
        AgentSettings(),
        runner=runner,
        config_reader=FakeConfigReader(None),
        describe_ttl_seconds=600.0,
        clock=clock,
    )
    entry = make_entry(approot=approot)
    state = ProjectState(name="demo", status="running")

    await service.enrich(entry, state)
    assert service.should_describe("demo") is False

    clock.now = 601.0
    assert service.should_describe("demo") is True
    await service.enrich(entry, state)
    assert runner.calls == 2

    service.invalidate("demo")
    assert service.should_describe("demo") is True


async def test_enrich_runner_exception_keeps_state_without_config(tmp_path: Path) -> None:
    approot = make_approot(tmp_path)
    runner = FakeRunner(error=RuntimeError("unexpected"))
    reader = FakeConfigReader(None)
    service = EnrichmentService(AgentSettings(), runner=runner, config_reader=reader)
    state = ProjectState(name="demo", status="running", php_version="8.1")

    enriched = await service.enrich(make_entry(approot=approot), state)

    assert runner.calls == 1
    assert reader.calls == 1
    assert enriched == state


async def test_enrich_running_without_approot_skips_runner(tmp_path: Path) -> None:
    runner = FakeRunner(read_fixture("wrapper.json"))
    reader = FakeConfigReader(ConfigFields(type="php"))
    service = EnrichmentService(AgentSettings(), runner=runner, config_reader=reader)
    state = ProjectState(name="demo", status="running")

    enriched = await service.enrich(make_entry(approot=None), state)

    assert runner.calls == 0
    assert reader.calls == 1
    assert enriched.type == "php"
