"""Fence stale admin edits to workspace monthly limits.

Revision ID: 032
Revises: 031
"""
import sqlalchemy as sa
from alembic import op

revision = "032"
down_revision = "031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("budget_version", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("workspaces", "budget_version")
