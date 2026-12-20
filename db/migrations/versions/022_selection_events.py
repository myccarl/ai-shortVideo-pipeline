"""Append-only observations of presentations, choices and effective inputs."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "022"
down_revision = "021"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "selection_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("project_id", sa.String(16), sa.ForeignKey("web_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("clip_index", sa.Integer, nullable=False),
        *(sa.Column(k, sa.String(64), nullable=False) for k in ("event_key", "round_id", "presentation_id")),
        sa.Column("stage", sa.String(8), nullable=False),
        sa.Column("kind", sa.String(18), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        *(sa.Column(k, sa.Text, nullable=False) for k in ("category", "model", "rule_version")),
        sa.Column("blind", sa.Boolean, nullable=False),
        sa.Column("chosen", sa.Integer),
        sa.Column("recommended", sa.Integer),
        sa.Column("exclusion", sa.String(32), nullable=False),
        sa.Column("elapsed_ms", sa.Integer),
        sa.Column("cost", sa.Float, nullable=False),
        sa.Column("measured", sa.Float, nullable=False),
        sa.Column("snapshot", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("workspace_id", "project_id", "event_key", name="uq_selection_event"),
    )
    op.create_index("ix_selection_round", "selection_events", ["workspace_id", "project_id", "round_id", "id"])
    op.create_index("ix_selection_report", "selection_events", ["workspace_id", "stage", "created_at"])
    op.create_index("ix_selection_view", "selection_events", ["workspace_id", "project_id", "presentation_id"])


def downgrade():
    op.drop_table("selection_events")
