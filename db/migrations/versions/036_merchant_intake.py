"""Merchant profiles, single-product work orders, permissions and revision receipts."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "036"
down_revision = "035"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "merchant_profiles",
        sa.Column("workspace_id", sa.String(16), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("profile", JSONB, nullable=False),
        sa.Column("brand_digest", sa.String(64), nullable=False),
    )
    op.create_table(
        "commercial_orders",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("workspace_id", sa.String(16), sa.ForeignKey("merchant_profiles.workspace_id"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("profile_revision", sa.Integer(), nullable=False),
        sa.Column("profile", JSONB, nullable=False),
        sa.Column("brand_digest", sa.String(64), nullable=False),
        sa.Column("product_digest", sa.String(64), nullable=False),
        sa.Column("fields", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("workspace_id", "id", name="uq_commercial_order_scope"),
    )
    op.create_table(
        "asset_grants",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("order_id", sa.String(16), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("terms", JSONB, nullable=False),
        sa.Column("withdrawals", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["workspace_id", "order_id"], ["commercial_orders.workspace_id", "commercial_orders.id"]),
    )
    op.create_index("ix_grant_scope", "asset_grants", ["workspace_id", "order_id"])
    op.create_table(
        "merchant_requests",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("workspace_id", sa.String(16), sa.ForeignKey("merchant_profiles.workspace_id"), nullable=False),
        sa.Column("actor_id", sa.String(16), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("entity_id", sa.String(16), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("event", sa.String(100), nullable=False),
        sa.Column("snapshot", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("workspace_id", "actor_id", "request_id", name="uq_merchant_replay"),
        sa.UniqueConstraint("workspace_id", "entity_id", "revision", name="uq_merchant_revision"),
    )


def downgrade():
    # Prevent a concurrent intake from being silently destroyed between check and DROP.
    tables = ("merchant_requests", "asset_grants", "commercial_orders", "merchant_profiles")
    op.execute("LOCK TABLE merchant_profiles, commercial_orders, asset_grants, merchant_requests IN ACCESS EXCLUSIVE MODE")
    for table in tables:
        if op.get_bind().scalar(sa.text(f"SELECT EXISTS (SELECT 1 FROM {table})")):
            raise RuntimeError("036 contains merchant data. Disable writes and retain the records.")
    for table in tables:
        op.drop_table(table)
