"""Stage 6c: manual publication bindings and command history."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "033"
down_revision = "032"
branch_labels = depends_on = None


def _experiment():
    return sa.Column("experiment_id", sa.String(16), sa.ForeignKey("experiments.id", ondelete="CASCADE"), nullable=False)


def upgrade():
    op.create_table(
        "experiment_publications",
        sa.Column("id", sa.String(16), primary_key=True), _experiment(),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("label", sa.String(4), nullable=False),
        sa.Column("platform", sa.String(32), nullable=False),
        sa.Column("account", sa.String(80), nullable=False),
        sa.Column("item_id", sa.String(160)),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("binding_version", sa.Integer, nullable=False),
        sa.Column("manifest", JSONB, nullable=False),
        sa.Column("details", JSONB, nullable=False),
        sa.UniqueConstraint("workspace_id", "platform", "account", "item_id", name="uq_publication_item"),
    )
    op.create_index("ix_publications_experiment", "experiment_publications", ["experiment_id", "label"])
    op.create_table(
        "experiment_audit",
        sa.Column("id", sa.String(16), primary_key=True), _experiment(),
        sa.Column("request_id", sa.String(80), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("details", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("experiment_id", "request_id", name="uq_experiment_audit_request"),
    )
    op.create_index("ix_experiment_audit_scope", "experiment_audit", ["experiment_id", "operation", "created_at"])


def downgrade():
    op.drop_table("experiment_audit")
    op.drop_table("experiment_publications")
