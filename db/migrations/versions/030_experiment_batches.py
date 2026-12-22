"""Stage 6b experiment batches and deduplicated action-level ledger tables.

Revision ID: 030
Revises: 029
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "030"
down_revision = "029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "experiment_batches",
        sa.Column("id", sa.String(length=16), nullable=False),
        sa.Column("workspace_id", sa.String(length=16), nullable=False),
        sa.Column("project_id", sa.String(length=12), nullable=False),
        sa.Column("experiment_id", sa.String(length=16), nullable=False),
        sa.Column("request_id", sa.String(length=80), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("quote_id", sa.String(length=64), nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column("rule_version", sa.String(length=32), nullable=False),
        sa.Column("rate_version", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="queued", nullable=False),
        sa.Column("is_simulated", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("total_limit_cny", sa.Numeric(precision=12, scale=4), nullable=False),
        sa.Column("confirmed_cny", sa.Numeric(precision=12, scale=4), nullable=False),
        sa.Column("settled_cny", sa.Numeric(precision=12, scale=4), server_default="0", nullable=False),
        sa.Column("unverified_cny", sa.Numeric(precision=12, scale=4), server_default="0", nullable=False),
        sa.Column("released_cny", sa.Numeric(precision=12, scale=4), server_default="0", nullable=False),
        sa.Column("usage_charge_id", sa.Integer(), nullable=True),
        sa.Column("quote_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("outcome", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("actor", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["experiment_id"], ["experiments.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["web_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["usage_charge_id"], ["usage_charges.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "project_id", "request_id", name="uq_experiment_batch_request"),
    )
    op.create_index(
        "ix_experiment_batches_scope",
        "experiment_batches",
        ["workspace_id", "project_id", "experiment_id", "created_at"],
    )

    op.create_table(
        "experiment_batch_actions",
        sa.Column("id", sa.String(length=16), nullable=False),
        sa.Column("batch_id", sa.String(length=16), nullable=False),
        sa.Column("workspace_id", sa.String(length=16), nullable=False),
        sa.Column("project_id", sa.String(length=12), nullable=False),
        sa.Column("experiment_id", sa.String(length=16), nullable=False),
        sa.Column("action_key", sa.String(length=120), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("owner_label", sa.String(length=4), nullable=False),
        sa.Column("consumers", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("target_node", sa.String(length=120), nullable=False),
        sa.Column("order_id", sa.String(length=32), nullable=True),
        sa.Column("task_id", sa.String(length=120), nullable=True),
        sa.Column("state", sa.String(length=24), server_default="ready", nullable=False),
        sa.Column("limit_cny", sa.Numeric(precision=12, scale=4), nullable=False),
        sa.Column("settled_cny", sa.Numeric(precision=12, scale=4), nullable=True),
        sa.Column("unverified_cny", sa.Numeric(precision=12, scale=4), server_default="0", nullable=False),
        sa.Column("released_cny", sa.Numeric(precision=12, scale=4), server_default="0", nullable=False),
        sa.Column("receipt", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["experiment_batches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["experiment_id"], ["experiments.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["order_id"], ["scene_orders.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["web_projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("batch_id", "action_key", name="uq_experiment_batch_action_key"),
    )
    op.create_index(
        "ix_experiment_batch_actions_scope",
        "experiment_batch_actions",
        ["workspace_id", "project_id", "batch_id", "seq"],
    )


def downgrade() -> None:
    op.drop_index("ix_experiment_batch_actions_scope", table_name="experiment_batch_actions")
    op.drop_table("experiment_batch_actions")
    op.drop_index("ix_experiment_batches_scope", table_name="experiment_batches")
    op.drop_table("experiment_batches")
