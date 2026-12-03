"""Audit-trail read API and CSV export (SPECS §7.4, §7.5).

Both routes require the ``audit.view`` permission, granted to Admin only, and
read from the shared ``audit`` table written by :func:`hub_web.audit.record_audit`.
They never mutate anything, so the CSRF double-submit does not apply (``GET``).

Filters are shared by the JSON listing and the CSV export: a half-open window
is *not* used, both bounds are inclusive (``at >= from`` and ``at <= to``).
Rows are joined with ``User`` only to resolve ``user_email``: a deleted user
keeps its ``user_id`` history through ``ON DELETE SET NULL``, so the join is
always an outer join and an unresolved email is serialised as ``null``.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session as DbSession

from ..db import get_db
from ..dependencies import require_permission
from ..errors import VALIDATION_ERROR, ApiError
from ..models import AuditEntry, User

router = APIRouter(prefix="/api/audit", tags=["audit"])

DEFAULT_LIMIT = 200
MAX_LIMIT = 1000

CSV_COLUMNS = (
    "at",
    "user_id",
    "user_email",
    "ip",
    "action",
    "target",
    "result",
    "details",
)


class AuditEntryOut(BaseModel):
    """One audit row as exposed by the read API."""

    id: int
    at: datetime
    user_id: int | None
    user_email: str | None
    ip: str
    action: str
    target: str
    result: str
    details: dict[str, Any]


class AuditResponse(BaseModel):
    """A page of audit rows plus the unpaginated total for the same filters."""

    entries: list[AuditEntryOut]
    total: int


def _naive_utc(value: datetime) -> datetime:
    """Normalise a datetime to the naive-UTC form SQLite persists.

    SQLite drops the offset, so an offset-aware bound must be converted to UTC
    first; a naive bound is assumed to already be UTC.
    """
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _as_utc(value: datetime) -> datetime:
    """Attach UTC to a naive stored timestamp so JSON is unambiguous."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True)
class _Filters:
    """The query-string filters shared by the listing and the CSV export."""

    from_: datetime | None = None
    to: datetime | None = None
    user: str | None = None
    action: str | None = None

    def validate(self) -> None:
        """Reject an inverted window with the normalised 422 envelope."""
        if (
            self.from_ is not None
            and self.to is not None
            and _naive_utc(self.from_) > _naive_utc(self.to)
        ):
            raise ApiError(
                422,
                VALIDATION_ERROR,
                "from must not be after to",
                {"field": "from"},
            )

    def conditions(self) -> list[ColumnElement[bool]]:
        """Build the SQL predicates for this filter set."""
        clauses: list[ColumnElement[bool]] = []
        if self.from_ is not None:
            clauses.append(AuditEntry.at >= _naive_utc(self.from_))
        if self.to is not None:
            clauses.append(AuditEntry.at <= _naive_utc(self.to))
        if self.user:
            value = self.user.strip()
            if value:
                email_match = func.lower(User.email) == value.lower()
                if value.isdigit():
                    clauses.append(or_(AuditEntry.user_id == int(value), email_match))
                else:
                    clauses.append(email_match)
        if self.action is not None:
            clauses.append(AuditEntry.action == self.action)
        return clauses


def _statement(filters: _Filters) -> Any:
    """Return the filtered SELECT with the user-email join, before paging."""
    return (
        select(AuditEntry, User.email)
        .outerjoin(User, AuditEntry.user_id == User.id)
        .where(*filters.conditions())
    )


def _query(
    db: DbSession,
    filters: _Filters,
    *,
    ascending: bool,
    limit: int | None = None,
    offset: int = 0,
) -> list[tuple[AuditEntry, str | None]]:
    """Execute the filtered query and return ``(entry, user_email)`` rows."""
    statement = _statement(filters)
    if ascending:
        statement = statement.order_by(AuditEntry.at.asc(), AuditEntry.id.asc())
    else:
        statement = statement.order_by(AuditEntry.at.desc(), AuditEntry.id.desc())
    if limit is not None:
        statement = statement.limit(limit)
    if offset:
        statement = statement.offset(offset)
    rows = db.execute(statement).all()
    return [(entry, email) for entry, email in rows]


def _count(db: DbSession, filters: _Filters) -> int:
    """Count every row matching ``filters``, ignoring pagination."""
    statement = (
        select(func.count())
        .select_from(AuditEntry)
        .outerjoin(User, AuditEntry.user_id == User.id)
        .where(*filters.conditions())
    )
    return int(db.scalar(statement) or 0)


def _serialize(entry: AuditEntry, user_email: str | None) -> AuditEntryOut:
    """Map an ORM entry and its joined email to the public model."""
    return AuditEntryOut(
        id=entry.id,
        at=_as_utc(entry.at),
        user_id=entry.user_id,
        user_email=user_email,
        ip=entry.ip,
        action=entry.action,
        target=entry.target,
        result=entry.result,
        details=dict(entry.details or {}),
    )


def _export_row(entry: AuditEntry, user_email: str | None) -> list[str]:
    """Render one secret-free CSV row; ``details`` is compact JSON."""
    return [
        _as_utc(entry.at).isoformat(),
        "" if entry.user_id is None else str(entry.user_id),
        user_email or "",
        entry.ip,
        entry.action,
        entry.target,
        entry.result,
        json.dumps(entry.details or {}, separators=(",", ":"), ensure_ascii=False),
    ]


Admin = Annotated[User, Depends(require_permission("audit.view"))]
Db = Annotated[DbSession, Depends(get_db)]


@router.get("", response_model=AuditResponse)
def list_audit(
    _admin: Admin,
    db: Db,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    user: str | None = None,
    action: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AuditResponse:
    """Return a page of audit rows, newest first, with the filtered total."""
    filters = _Filters(from_=from_, to=to, user=user, action=action)
    filters.validate()
    rows = _query(db, filters, ascending=False, limit=limit, offset=offset)
    total = _count(db, filters)
    return AuditResponse(
        entries=[_serialize(entry, email) for entry, email in rows],
        total=total,
    )


@router.get("/export.csv", response_model=None)
def export_audit(
    _admin: Admin,
    db: Db,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    user: str | None = None,
    action: str | None = None,
) -> Response:
    """Export every matching audit row as UTF-8 CSV, oldest first."""
    filters = _Filters(from_=from_, to=to, user=user, action=action)
    filters.validate()
    rows = _query(db, filters, ascending=True)

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for entry, email in rows:
        writer.writerow(_export_row(entry, email))

    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="ddev-hub-audit.csv"',
        },
    )
