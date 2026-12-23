"""Stage 6e: frozen comparisons and revocable evidence."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "035"
down_revision = "034"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "experiment_reports",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("experiment_id", sa.String(16), sa.ForeignKey("experiments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("evidence_hash", sa.String(64), nullable=False),
        sa.Column("report", JSONB, nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("invalidated", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("approval", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("scope", JSONB),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("experiment_id", "evidence_hash", name="uq_experiment_report_evidence"),
    )
    op.create_index("ix_report_owner", "experiment_reports", ["workspace_id", "actor", "approval"])


def downgrade():
    op.drop_table("experiment_reports")
