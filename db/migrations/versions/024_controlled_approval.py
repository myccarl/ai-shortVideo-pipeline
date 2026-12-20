"""Workspace review policies and append-only audit trail."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "024"
down_revision = "023"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "approval_policies",
        sa.Column("workspace_id", sa.String(16), primary_key=True),
        sa.Column("stage", sa.String(8), primary_key=True),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("mode", sa.String(12), nullable=False),
        sa.Column("settings", JSONB, nullable=False),
        sa.Column("binding", JSONB, nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "approval_audit",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("stage", sa.String(8), nullable=False),
        sa.Column("project_id", sa.String(16)),
        sa.Column("clip_index", sa.Integer),
        sa.Column("event_key", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("sampled", sa.Boolean, nullable=False),
        sa.Column("details", JSONB, nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("workspace_id", "stage", "event_key", name="uq_approval_event"),
    )
    op.create_index("ix_approval_audit", "approval_audit", ["workspace_id", "stage", "kind", "id"])
    op.create_index("ix_approval_project", "approval_audit",
                    ["workspace_id", "project_id", "clip_index", "stage", "id"])


def downgrade():
    op.drop_table("approval_audit")
    op.drop_table("approval_policies")
