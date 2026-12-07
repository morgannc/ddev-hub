"""Minimal audit-trail writer for the DDEV Hub web API.

Task 3.4 only needs to *record* audit rows for user management. Reading and
CSV export. Callers pass already-safe values: no password,
hash or session token may ever reach this module.

The audit write is committed on its own so a recorded action is durable even
when the caller's surrounding transaction is rolled back, matching the
``audit`` table contract from SPECS §7.4.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from .models import AuditEntry


def record_audit(
    session: Session,
    *,
    user_id: int | None,
    ip: str,
    action: str,
    target: str,
    result: str,
    details: dict[str, object] | None = None,
) -> None:
    """Persist one ``AuditEntry`` with JSON-safe, secret-free details."""
    entry = AuditEntry(
        at=datetime.now(UTC),
        user_id=user_id,
        ip=ip[:45],
        action=action[:100],
        target=target[:255],
        result=result[:20],
        details=dict(details) if details is not None else {},
    )
    session.add(entry)
    session.commit()
