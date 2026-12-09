"""Round W web projects, events, and asset registry tables

Revision ID: 014
Revises: 013
Create Date: 2026-12-08
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "014"
down_revision: Union[str, None] = "013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "web_projects",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("title", sa.Text(), nullable=False, server_default=""),
        sa.Column("theme", sa.Text(), nullable=False, server_default=""),
        sa.Column("mode", sa.String(32), nullable=False, server_default="vertical"),
        sa.Column("status", sa.String(32), nullable=False, server_default="draft"),
        sa.Column("conversation_id", sa.String(128), nullable=False, unique=True),
        sa.Column("storyboard_id", sa.String(16), nullable=True),
        sa.Column("last_video_id", sa.String(16), nullable=True),
        sa.Column("cover_path", sa.Text(), nullable=False, server_default=""),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_web_projects_status", "web_projects", ["status"])
    op.create_index("ix_web_projects_conversation_id", "web_projects", ["conversation_id"], unique=True)
    op.create_index("ix_web_projects_storyboard_id", "web_projects", ["storyboard_id"])

    op.create_table(
        "web_project_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            sa.String(16),
            sa.ForeignKey("web_projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("payload", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_web_project_events_project_id", "web_project_events", ["project_id"])

    op.create_table(
        "web_assets",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column(
            "project_id",
            sa.String(16),
            sa.ForeignKey("web_projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(32), nullable=False, server_default="video"),
        sa.Column("title", sa.Text(), nullable=False, server_default=""),
        sa.Column("rel_path", sa.Text(), nullable=False),
        sa.Column(
            "mime_type",
            sa.String(64),
            nullable=False,
            server_default="application/octet-stream",
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_web_assets_project_id", "web_assets", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_web_assets_project_id", table_name="web_assets")
    op.drop_table("web_assets")
    op.drop_index("ix_web_project_events_project_id", table_name="web_project_events")
    op.drop_table("web_project_events")
    op.drop_index("ix_web_projects_storyboard_id", table_name="web_projects")
    op.drop_index("ix_web_projects_conversation_id", table_name="web_projects")
    op.drop_index("ix_web_projects_status", table_name="web_projects")
    op.drop_table("web_projects")
