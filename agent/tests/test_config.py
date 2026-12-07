"""Unit tests for the agent settings parsed from the environment.

No test reads ``os.environ`` or touches the host: every case passes an explicit
mapping to :meth:`AgentSettings.from_env`.
"""

from __future__ import annotations

from hub_agent.config import AgentSettings


def test_defaults_when_the_environment_is_empty() -> None:
    settings = AgentSettings.from_env({})

    assert settings.enrich_concurrency == 6
    assert settings.startup_sizes_delay == 60.0
    assert settings.sizes_per_tick == 8


def test_tuning_values_are_parsed() -> None:
    settings = AgentSettings.from_env(
        {
            "HUB_ENRICH_CONCURRENCY": "10",
            "HUB_STARTUP_SIZES_DELAY": "15.5",
            "HUB_SIZES_PER_TICK": "3",
        }
    )

    assert settings.enrich_concurrency == 10
    assert settings.startup_sizes_delay == 15.5
    assert settings.sizes_per_tick == 3


def test_enrichment_concurrency_is_clamped() -> None:
    assert AgentSettings.from_env({"HUB_ENRICH_CONCURRENCY": "0"}).enrich_concurrency == 1
    assert AgentSettings.from_env({"HUB_ENRICH_CONCURRENCY": "99"}).enrich_concurrency == 16
    assert AgentSettings.from_env({"HUB_ENRICH_CONCURRENCY": "nope"}).enrich_concurrency == 6


def test_sizes_per_tick_is_clamped() -> None:
    assert AgentSettings.from_env({"HUB_SIZES_PER_TICK": "0"}).sizes_per_tick == 1
    assert AgentSettings.from_env({"HUB_SIZES_PER_TICK": "-4"}).sizes_per_tick == 1
    assert AgentSettings.from_env({"HUB_SIZES_PER_TICK": "bad"}).sizes_per_tick == 8


def test_startup_sizes_delay_is_non_negative() -> None:
    assert AgentSettings.from_env({"HUB_STARTUP_SIZES_DELAY": "-5"}).startup_sizes_delay == 0.0
    assert AgentSettings.from_env({"HUB_STARTUP_SIZES_DELAY": "bad"}).startup_sizes_delay == 60.0
