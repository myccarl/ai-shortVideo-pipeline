"""Confirmed video budgets, attempt receipts and reconciliation."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "023"
down_revision = "022"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "take_batches",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("project_id", sa.String(16), sa.ForeignKey("web_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("clip_index", sa.Integer, nullable=False),
        sa.Column("request_id", sa.String(80), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        *(sa.Column(k, JSONB, nullable=False) for k in ("quote", "receipts", "outcome")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("workspace_id", "project_id", "request_id", name="uq_take_request"),
    )
    op.create_index("ix_take_project", "take_batches", ["workspace_id", "project_id", "clip_index", "created_at"])
    op.create_index("ix_take_status", "take_batches", ["status"])


def downgrade():
    op.drop_table("take_batches")
