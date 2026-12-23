"""Stage 6d. Legacy ownership is unknown until confirmed; new cumulative snapshots are isolated."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "034"
down_revision = "033"
branch_labels = depends_on = None


def upgrade():
    op.add_column("video_records", sa.Column("workspace_id", sa.String(16), nullable=True))
    op.create_index("ix_video_records_workspace_id", "video_records", ["workspace_id"])
    op.create_table(
        "experiment_metrics",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("experiment_id", sa.String(16), sa.ForeignKey("experiments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("publication_id", sa.String(16), sa.ForeignKey("experiment_publications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("binding_version", sa.Integer, nullable=False),
        sa.Column("import_id", sa.String(16), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observed_source", sa.String(48), nullable=False),
        sa.Column("line_no", sa.Integer, nullable=False),
        sa.Column("metrics", JSONB, nullable=False),
        sa.Column("revoked", sa.Boolean, server_default=sa.false(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("publication_id", "binding_version", "observed_at", "revision", name="uq_experiment_metric_rev"),
    )
    op.create_index("ix_experiment_metric_import", "experiment_metrics", ["experiment_id", "import_id"])


def downgrade():
    op.drop_table("experiment_metrics")
    op.drop_index("ix_video_records_workspace_id", table_name="video_records")
    op.drop_column("video_records", "workspace_id")
