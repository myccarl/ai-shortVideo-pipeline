"""Opt-in scene arrangements and append-only branch revisions. No automatic import."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "025"
down_revision = "024"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "scene_branches",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("project_id", sa.String(16), sa.ForeignKey("web_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("creation_key", sa.String(80), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("parent_id", sa.String(16)),
        sa.Column("parent_revision", sa.Integer),
        sa.Column("head", sa.Integer, nullable=False),
        sa.UniqueConstraint("workspace_id", "project_id", "creation_key", name="uq_scene_creation"),
    )
    op.create_table(
        "scene_revisions",
        sa.Column("branch_id", sa.String(16), sa.ForeignKey("scene_branches.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("revision", sa.Integer, primary_key=True),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("project_id", sa.String(16), nullable=False),
        sa.Column("request_id", sa.String(80), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("undo_to", sa.Integer),
        sa.Column("snapshot", JSONB, nullable=False),
        sa.Column("projection", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("branch_id", "request_id", name="uq_scene_request"),
    )
    op.create_index("ix_scene_history", "scene_revisions", ["workspace_id", "project_id", "branch_id", "revision"])


def downgrade():
    op.drop_table("scene_revisions")
    op.drop_table("scene_branches")
