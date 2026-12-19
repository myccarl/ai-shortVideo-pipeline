"""Shadow project graphs. Revision 019, follows 018."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "019"
down_revision = "018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "graph_nodes",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("project_id", sa.String(16), sa.ForeignKey("web_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("clip_no", sa.Integer()),
        sa.Column("current_version_id", sa.String(16)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("project_id", "key", name="uq_graph_node_key"),
    )
    op.create_table(
        "graph_versions",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("node_id", sa.String(16), sa.ForeignKey("graph_nodes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("label", sa.String(128), nullable=False),
        sa.Column("inputs", JSONB(), nullable=False),
        sa.Column("upstream", JSONB(), nullable=False),
        sa.Column("cost_cny", sa.Numeric(12, 4)),
        sa.Column("score", sa.Float()),
        sa.Column("picked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("file_ref", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("node_id", "label", name="uq_graph_version_label"),
    )
    op.create_foreign_key("fk_graph_current_version", "graph_nodes", "graph_versions",
                          ["current_version_id"], ["id"], ondelete="SET NULL")
    op.create_table(
        "graph_edges",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("project_id", sa.String(16), sa.ForeignKey("web_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column("source_node_id", sa.String(16), sa.ForeignKey("graph_nodes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("target_node_id", sa.String(16), sa.ForeignKey("graph_nodes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.UniqueConstraint("project_id", "source_node_id", "target_node_id", "kind", name="uq_graph_edge"),
    )
    for table in ("graph_nodes", "graph_versions", "graph_edges"):
        op.create_index(f"ix_{table}_workspace_id", table, ["workspace_id"])


def downgrade() -> None:
    op.drop_table("graph_edges")
    op.drop_constraint("fk_graph_current_version", "graph_nodes", type_="foreignkey")
    op.drop_table("graph_versions")
    op.drop_table("graph_nodes")
