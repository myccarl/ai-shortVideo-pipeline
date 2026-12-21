"""Branch lifecycle and independent studio audit trail."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "027"
down_revision = "026"
branch_labels = None
depends_on = None


def upgrade():
    for name in ("archived", "chosen"):
        op.add_column(
            "scene_branches", sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false())
        )
    op.add_column(
        "scene_branches", sa.Column("meta_version", sa.Integer(), nullable=False, server_default="0")
    )
    op.execute("UPDATE scene_branches SET chosen=true WHERE parent_id IS NULL")
    op.create_table(
        "scene_branch_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("project_id", sa.String(16), nullable=False),
        sa.Column(
            "branch_id", sa.String(16), sa.ForeignKey("scene_branches.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("request_id", sa.String(80), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("details", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("branch_id", "request_id", name="uq_branch_event_request"),
    )
    op.create_index("ix_branch_events", "scene_branch_events", ["workspace_id", "project_id", "id"])


def downgrade():
    op.drop_table("scene_branch_events")
    for name in ("meta_version", "chosen", "archived"):
        op.drop_column("scene_branches", name)
