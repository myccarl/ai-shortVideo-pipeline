"""Branch-scoped scene confirmations, action receipts and candidate results."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "026"
down_revision = "025"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "scene_orders",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("project_id", sa.String(16), nullable=False),
        sa.Column(
            "branch_id", sa.String(16), sa.ForeignKey("scene_branches.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("request_id", sa.String(80), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("quote", JSONB, nullable=False),
        sa.Column("actions", JSONB, nullable=False),
        sa.Column("outcome", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("workspace_id", "project_id", "request_id", name="uq_scene_order_request"),
    )
    op.create_index("ix_scene_orders", "scene_orders", ["workspace_id", "project_id", "branch_id", "status"])


def downgrade():
    op.drop_table("scene_orders")
