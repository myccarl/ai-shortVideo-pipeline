"""Append-only scene and final-cut A/B comparison decisions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "028"
down_revision = "027"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "scene_comparisons",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column(
            "project_id",
            sa.String(16),
            sa.ForeignKey("web_projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("scene_id", sa.String(64)),
        sa.Column(
            "left_branch_id",
            sa.String(16),
            sa.ForeignKey("scene_branches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("left_revision", sa.Integer(), nullable=False),
        sa.Column(
            "right_branch_id",
            sa.String(16),
            sa.ForeignKey("scene_branches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("right_revision", sa.Integer(), nullable=False),
        sa.Column("presentation_id", sa.String(64), nullable=False),
        sa.Column("comparison_hash", sa.String(64), nullable=False),
        sa.Column("request_id", sa.String(80), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("choice", sa.String(16), nullable=False),
        sa.Column("chosen_branch_id", sa.String(16)),
        sa.Column("chosen_revision", sa.Integer()),
        sa.Column("display_order", JSONB, nullable=False),
        sa.Column("checklist", JSONB, nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("diff", JSONB, nullable=False),
        sa.Column("left_snapshot", JSONB, nullable=False),
        sa.Column("right_snapshot", JSONB, nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("workspace_id", "project_id", "request_id", name="uq_scene_comparison_request"),
    )
    op.create_index("ix_scene_comparisons", "scene_comparisons", ["workspace_id", "project_id", "id"])


def downgrade():
    op.drop_index("ix_scene_comparisons", table_name="scene_comparisons")
    op.drop_table("scene_comparisons")
