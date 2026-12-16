"""Metrics import: platform / source / published title on video_metrics

Revision ID: 016
Revises: 015
Create Date: 2026-12-15
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "016"
down_revision: Union[str, None] = "015"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("video_metrics", sa.Column("platform", sa.String(16), nullable=False, server_default=""))
    op.add_column("video_metrics", sa.Column("source", sa.String(16), nullable=False, server_default="manual"))
    op.add_column("video_metrics", sa.Column("platform_title", sa.Text(), nullable=False, server_default=""))
    op.add_column("video_metrics", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("video_metrics", sa.Column("favorites", sa.Integer(), nullable=False, server_default="0"))
    op.create_index("ix_video_metrics_platform", "video_metrics", ["platform"])
    op.create_index("ix_video_metrics_video_platform_created", "video_metrics", ["video_id", "platform", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_video_metrics_video_platform_created", table_name="video_metrics")
    op.drop_index("ix_video_metrics_platform", table_name="video_metrics")
    for col in ("favorites", "published_at", "platform_title", "source", "platform"):
        op.drop_column("video_metrics", col)
