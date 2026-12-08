"""Exceptions raised by the enrichment parsers."""

from __future__ import annotations


class DescribeError(Exception):
    """Raised when ``ddev describe`` cannot be run or parsed."""


class ConfigError(Exception):
    """Raised when ``.ddev/config.yaml`` is not a usable YAML mapping."""
