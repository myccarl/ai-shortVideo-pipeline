"""A private client review round and its short-lived viewing sessions."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "039"
down_revision = "038"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "review_rounds",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("order_id", sa.String(16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("actor_id", sa.String(16), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("reviewer", sa.String(64), nullable=False),
        sa.Column("invite_hash", sa.String(64), nullable=False),
        sa.Column("snapshot", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_by", sa.String(16)),
        sa.Column("feedback", JSONB),
        sa.ForeignKeyConstraint(["workspace_id", "order_id", "version"],
                                ["delivery_versions.workspace_id", "delivery_versions.order_id", "delivery_versions.version"]),
        sa.UniqueConstraint("workspace_id", "actor_id", "request_id"),
    )
    op.create_index("ix_review_order", "review_rounds", ["workspace_id", "order_id"])
    op.create_table(
        "review_sessions",
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("round_id", sa.String(32), sa.ForeignKey("review_rounds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_review_sessions_round_id", "review_sessions", ["round_id"])


def downgrade():
    op.execute("LOCK TABLE review_rounds IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM review_rounds)")):
        raise RuntimeError("039 contains review records. Disable client access and retain the records.")
    op.drop_table("review_sessions")
    op.drop_table("review_rounds")
