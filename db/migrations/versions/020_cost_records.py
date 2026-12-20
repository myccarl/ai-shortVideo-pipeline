"""Quoted vs. actual cost per paid generation. Revision 020, follows 019."""
from alembic import op
import sqlalchemy as sa

revision = "020"
down_revision = "019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cost_records",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("project_id", sa.String(16), nullable=True),
        sa.Column("conversation_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("model", sa.String(64), nullable=False, server_default=""),
        sa.Column("duration_sec", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("quoted_cny", sa.Numeric(12, 4), nullable=False),
        sa.Column("actual_cny", sa.Numeric(12, 4), nullable=True),
        sa.Column("verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_cost_records_workspace_id", "cost_records", ["workspace_id"])
    op.create_index("ix_cost_records_provider", "cost_records", ["provider"])
    op.create_index("ix_cost_records_created_at", "cost_records", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_cost_records_created_at", table_name="cost_records")
    op.drop_index("ix_cost_records_provider", table_name="cost_records")
    op.drop_index("ix_cost_records_workspace_id", table_name="cost_records")
    op.drop_table("cost_records")
