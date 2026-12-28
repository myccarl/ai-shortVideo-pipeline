"""Internal merchant brief revisions, bound to a single workspace and order."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "037"
down_revision = "036"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "brief_versions",
        sa.Column("workspace_id", sa.String(16), primary_key=True),
        sa.Column("order_id", sa.String(16), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("actor_id", sa.String(16), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("action", sa.String(12), nullable=False),
        sa.Column("snapshot", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id", "order_id"], ["commercial_orders.workspace_id", "commercial_orders.id"]),
        sa.UniqueConstraint("workspace_id", "actor_id", "request_id", name="uq_brief_request"),
    )


def downgrade():
    op.execute("LOCK TABLE brief_versions IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM brief_versions)")):
        raise RuntimeError("037 contains brief versions. Disable writes and retain the records.")
    op.drop_table("brief_versions")
