"""Workspace-scoped opening image requests and reviews."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "021"
down_revision = "020"
branch_labels = None
depends_on = None


def _scope():
    return (
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("project_id", sa.String(16), sa.ForeignKey("web_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def upgrade():
    op.create_table(
        "frame_batches", *_scope(),
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("request_id", sa.String(80), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("clip_index", sa.Integer, nullable=False),
        sa.Column("start_n", sa.Integer, nullable=False),
        sa.Column("requested", sa.Integer, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("details", JSONB, nullable=False),
        sa.UniqueConstraint("workspace_id", "project_id", "request_id", name="uq_frame_request"),
        sa.UniqueConstraint("workspace_id", "project_id", "clip_index", "start_n", name="uq_frame_start"),
    )
    op.create_table(
        "frame_evaluations", *_scope(),
        sa.Column("candidate_id", sa.String(32), primary_key=True),
        sa.Column("batch_id", sa.String(32), sa.ForeignKey("frame_batches.id", ondelete="CASCADE"), nullable=False),
        sa.Column("n", sa.Integer, nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("rule_version", sa.String(32), nullable=False),
        sa.Column("result", JSONB, nullable=False),
        sa.UniqueConstraint("batch_id", "n", "rule_version", name="uq_frame_evaluation"),
    )
    op.create_index("ix_frame_reuse", "frame_evaluations",
                    ["workspace_id", "project_id", "input_hash", "content_hash", "rule_version"])


def downgrade():
    op.drop_table("frame_evaluations")
    op.drop_table("frame_batches")
