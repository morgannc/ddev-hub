"""Align the ``jobs`` table with SPECS §7.3.

Renames ``action`` to ``type``, replaces the inline ``log`` column with a
``log_path`` pointing at ``data/jobs/<id>.log`` and updates the action check
constraint. SQLite needs batch mode for the rename/drop pair.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-01 16:40:00 UTC

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("jobs", recreate="always") as batch:
        batch.drop_constraint("ck_jobs_action", type_="check")
        batch.alter_column("action", new_column_name="type")
        batch.add_column(sa.Column("log_path", sa.String(length=255), nullable=True))
        batch.drop_column("log")
        batch.create_check_constraint(
            "ck_jobs_type",
            "type IN ('start', 'stop', 'restart')",
        )


def downgrade() -> None:
    with op.batch_alter_table("jobs", recreate="always") as batch:
        batch.drop_constraint("ck_jobs_type", type_="check")
        batch.alter_column("type", new_column_name="action")
        batch.add_column(sa.Column("log", sa.Text(), nullable=False, server_default=""))
        batch.drop_column("log_path")
        batch.create_check_constraint(
            "ck_jobs_action",
            "action IN ('start', 'stop', 'restart')",
        )
