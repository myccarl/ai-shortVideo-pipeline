"""User-created characters (characters.yaml presets become read-only examples)

Revision ID: 017
Revises: 016
Create Date: 2026-12-16
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "017"
down_revision: Union[str, None] = "016"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "characters",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("display_name", sa.String(64), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("visual_tags", sa.Text(), nullable=False, server_default=""),
        sa.Column("profile", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("compatible_styles", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("kind", sa.String(16), nullable=False, server_default="fictional"),
        sa.Column("consent", sa.JSON(), nullable=True),
        sa.Column("source_key", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_characters_deleted_at", "characters", ["deleted_at"])


def downgrade() -> None:
    op.drop_index("ix_characters_deleted_at", table_name="characters")
    op.drop_table("characters")
