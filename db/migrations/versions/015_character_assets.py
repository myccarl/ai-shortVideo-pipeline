"""Round 2: character asset library (multi-angle reference images) + per-project video model

Revision ID: 015
Revises: 014
Create Date: 2026-12-10
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "015"
down_revision: Union[str, None] = "014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "character_assets",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("character_key", sa.String(64), nullable=False),
        sa.Column("view", sa.String(32), nullable=False, server_default="front"),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("source", sa.String(16), nullable=False, server_default="upload"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("provider_element_ids", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_character_assets_character_key", "character_assets", ["character_key"])
    op.create_index(
        "ux_character_assets_key_path", "character_assets", ["character_key", "path"], unique=True
    )
    op.add_column("web_projects", sa.Column("video_provider", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("web_projects", "video_provider")
    op.drop_index("ux_character_assets_key_path", table_name="character_assets")
    op.drop_index("ix_character_assets_character_key", table_name="character_assets")
    op.drop_table("character_assets")
