"""Stage 6a publish experiments and variant draft records."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "029"
down_revision = "028"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "experiments",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column(
            "project_id",
            sa.String(16),
            sa.ForeignKey("web_projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("request_id", sa.String(80), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("preview_hash", sa.String(64), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
        sa.Column("is_simulated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "parent_branch_id",
            sa.String(16),
            sa.ForeignKey("scene_branches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("parent_revision", sa.Integer(), nullable=False),
        sa.Column("source_revision", sa.Integer()),
        sa.Column("final_asset_id", sa.String(16)),
        sa.Column("final_sha256", sa.String(64)),
        sa.Column("platform", sa.String(32), nullable=False),
        sa.Column("account", sa.String(80), nullable=False),
        sa.Column("traffic_type", sa.String(16), nullable=False),
        sa.Column("window_hours", sa.Integer(), nullable=False),
        sa.Column("primary_metric", sa.String(32), nullable=False),
        sa.Column("rule_version", sa.String(32), nullable=False),
        sa.Column("baseline_snapshot", JSONB, nullable=False),
        sa.Column("summary", JSONB, nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("workspace_id", "project_id", "request_id", name="uq_experiment_request"),
    )
    op.create_index("ix_experiments_scope", "experiments", ["workspace_id", "project_id", "created_at"])

    op.create_table(
        "experiment_variants",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column(
            "experiment_id",
            sa.String(16),
            sa.ForeignKey("experiments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("workspace_id", sa.String(16), nullable=False),
        sa.Column(
            "project_id",
            sa.String(16),
            sa.ForeignKey("web_projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("label", sa.String(4), nullable=False),
        sa.Column("is_control", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "branch_id",
            sa.String(16),
            sa.ForeignKey("scene_branches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("branch_revision", sa.Integer(), nullable=False),
        sa.Column("factor", sa.String(32), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("intentional_changes", JSONB, nullable=False),
        sa.Column("input_diffs", JSONB, nullable=False),
        sa.Column("cascade_redos", JSONB, nullable=False),
        sa.Column("reused_items", JSONB, nullable=False),
        sa.Column("pending_outputs", JSONB, nullable=False),
        sa.Column("bgm_intent", JSONB),
        sa.Column("diff_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("experiment_id", "label", name="uq_experiment_variant_label"),
    )
    op.create_index(
        "ix_experiment_variants_scope",
        "experiment_variants",
        ["workspace_id", "project_id", "experiment_id"],
    )


def downgrade():
    op.drop_index("ix_experiment_variants_scope", table_name="experiment_variants")
    op.drop_table("experiment_variants")
    op.drop_index("ix_experiments_scope", table_name="experiments")
    op.drop_table("experiments")
