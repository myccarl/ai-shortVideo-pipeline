"""Widen project_id on Stage 6b batch tables from VARCHAR(12) to VARCHAR(16).

Revision ID: 031
Revises: 030
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "031"
down_revision = "030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "experiment_batches",
        "project_id",
        existing_type=sa.String(length=12),
        type_=sa.String(length=16),
        existing_nullable=False,
    )
    op.alter_column(
        "experiment_batch_actions",
        "project_id",
        existing_type=sa.String(length=12),
        type_=sa.String(length=16),
        existing_nullable=False,
    )


def downgrade() -> None:
    bind = op.get_bind()
    for table in ("experiment_batches", "experiment_batch_actions"):
        long_count = bind.execute(
            sa.text(f"SELECT COUNT(*) FROM {table} WHERE length(project_id) > 12")
        ).scalar()
        if long_count:
            raise RuntimeError(
                f"Cannot safely downgrade {table}.project_id to VARCHAR(12): "
                f"{long_count} row(s) have project_id longer than 12 characters. "
                "Migrate/archive those rows or keep revision 031; refusing to truncate data."
            )
    op.alter_column(
        "experiment_batch_actions",
        "project_id",
        existing_type=sa.String(length=16),
        type_=sa.String(length=12),
        existing_nullable=False,
    )
    op.alter_column(
        "experiment_batches",
        "project_id",
        existing_type=sa.String(length=16),
        type_=sa.String(length=12),
        existing_nullable=False,
    )
