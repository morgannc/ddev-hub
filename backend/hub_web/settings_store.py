"""Read and write functional settings in SQLite.

The web API filters the excluded projects out of every read and every SSE
frame before a client can see them. Reading stays best-effort so a broken
database never prevents startup; writing is explicit and must never fail
silently.

Reading: a missing table, unreadable database or malformed value yields an
empty set and a warning. Writing: invalid names are rejected with a 422 and a
database failure surfaces as a 500 ``web.internal_error``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from .config import Settings
from .db import create_engine_from_settings
from .errors import INTERNAL_ERROR, VALIDATION_ERROR, ApiError
from .models import Setting

EXCLUDED_PROJECTS_KEY = "excluded_projects"

_PROJECT_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$")

logger = logging.getLogger(__name__)


def _validated_names(names: Iterable[str]) -> set[str]:
    """Return the unique project names, or raise a 422 on the first invalid one."""
    validated: set[str] = set()
    for name in names:
        if not isinstance(name, str) or _PROJECT_NAME_RE.fullmatch(name) is None:
            raise ApiError(
                422,
                VALIDATION_ERROR,
                "invalid excluded project name",
                {"field": "excluded_projects"},
            )
        validated.add(name)
    return validated


def save_excluded_projects(settings: Settings, names: Iterable[str]) -> set[str]:
    """Replace and persist the excluded-project list, returning the new set.

    The JSON column stores a sorted list. A database failure is logged and
    translated to a 500 ``web.internal_error``: the caller must never believe
    an unpersisted exclusion was applied.
    """
    validated = _validated_names(names)
    stored = sorted(validated)
    engine: Engine | None = None
    try:
        engine = create_engine_from_settings(settings)
        with Session(engine) as session:
            row = session.get(Setting, EXCLUDED_PROJECTS_KEY)
            if row is None:
                row = Setting(
                    key=EXCLUDED_PROJECTS_KEY,
                    value=stored,
                    updated_at=datetime.now(UTC),
                )
                session.add(row)
            else:
                row.value = stored
                row.updated_at = datetime.now(UTC)
            session.commit()
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - persistence must not fail silently
        logger.exception("could not save excluded projects: %s", exc)
        raise ApiError(500, INTERNAL_ERROR, "could not save settings") from exc
    finally:
        if engine is not None:
            engine.dispose()
    return set(stored)


def load_excluded_projects(settings: Settings) -> set[str]:
    """Return the validated set of excluded project names.

    The ``settings`` row stores a JSON list under
    :data:`EXCLUDED_PROJECTS_KEY`. Only names matching the agent's project
    regex are kept; everything else is ignored. Any database or file error
    returns an empty set and logs a warning.
    """
    engine: Engine | None = None
    try:
        engine = create_engine_from_settings(settings)
        with Session(engine) as session:
            row = session.get(Setting, EXCLUDED_PROJECTS_KEY)
            value: object = row.value if row is not None else None
    except Exception as exc:  # noqa: BLE001 - startup must never fail here
        logger.warning("could not load excluded projects from the database: %s", exc)
        return set()
    finally:
        if engine is not None:
            engine.dispose()

    if value is None:
        return set()
    if not isinstance(value, list):
        logger.warning("ignoring malformed %s setting: not a list", EXCLUDED_PROJECTS_KEY)
        return set()

    names: set[str] = set()
    ignored = 0
    for item in value:
        if isinstance(item, str) and _PROJECT_NAME_RE.fullmatch(item):
            names.add(item)
        else:
            ignored += 1
    if ignored:
        logger.warning("ignored %d invalid excluded project name(s)", ignored)
    return names
