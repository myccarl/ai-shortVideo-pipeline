"""Frozen merchant canvas inputs, draft versions and idempotency receipts."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "038"
down_revision = "037"
branch_labels = depends_on = None


def _scope(*, primary=False):
    return (sa.Column("workspace_id", sa.String(16), nullable=False, primary_key=primary),
            sa.Column("order_id", sa.String(16), nullable=False, primary_key=primary))


def _created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _source():
    return sa.ForeignKeyConstraint(
        ["workspace_id", "order_id", "source_id"],
        ["commercial_sources.workspace_id", "commercial_sources.order_id", "commercial_sources.id"],
    )


def upgrade():
    op.create_table(
        "commercial_sources",
        sa.Column("id", sa.String(16), primary_key=True),
        *_scope(),
        sa.Column("brief_version", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.String(16), sa.ForeignKey("web_projects.id"), nullable=False, unique=True),
        sa.Column("job_id", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("snapshot", JSONB, nullable=False), _created(),
        sa.ForeignKeyConstraint(["workspace_id", "order_id", "brief_version"],
                                ["brief_versions.workspace_id", "brief_versions.order_id", "brief_versions.version"]),
        sa.UniqueConstraint("workspace_id", "order_id", "fingerprint", name="uq_source_content"),
        sa.UniqueConstraint("workspace_id", "order_id", "id", name="uq_source_scope"),
    )
    op.create_table(
        "delivery_versions", *_scope(primary=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("parent_version", sa.Integer()),
        sa.Column("source_id", sa.String(16), nullable=False, unique=True),
        sa.Column("media_sha256", sa.String(64), nullable=False),
        sa.Column("timeline_digest", sa.String(64), nullable=False), _created(), _source(),
        sa.ForeignKeyConstraint(["workspace_id", "order_id", "parent_version"],
                                ["delivery_versions.workspace_id", "delivery_versions.order_id", "delivery_versions.version"]),
    )
    op.create_table(
        "commercial_events",
        sa.Column("workspace_id", sa.String(16), primary_key=True),
        sa.Column("actor_id", sa.String(16), primary_key=True),
        sa.Column("request_id", sa.String(64), primary_key=True),
        sa.Column("order_id", sa.String(16), nullable=False),
        sa.Column("source_id", sa.String(16), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("event", sa.String(32), nullable=False), _created(), _source(),
    )


def downgrade():
    op.execute("LOCK TABLE commercial_sources, delivery_versions, commercial_events IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM commercial_sources)")):
        raise RuntimeError("038 contains frozen commercial sources. Disable imports and retain the records.")
    for name in ("commercial_events", "delivery_versions", "commercial_sources"):
        op.drop_table(name)
