"""Persist per-signal supervised paper target snapshots."""

import sqlalchemy as sa
from alembic import op

revision = "0016_supervised_paper_target_snapshots"
down_revision = "0015_training_job_bundles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "supervised_paper_target_snapshots",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("session_id", sa.String(length=36), nullable=False),
        sa.Column("signal_session", sa.Date(), nullable=False),
        sa.Column("strategy_id", sa.Integer(), nullable=False),
        sa.Column("strategy_version", sa.Integer(), nullable=False),
        sa.Column("strategy_name", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("weights", sa.JSON(), nullable=True),
        sa.Column("cash_weight", sa.Float(), nullable=True),
        sa.Column("rights_lineage", sa.JSON(), nullable=True),
        sa.Column("planned_order_ids", sa.JSON(), nullable=False),
        sa.Column("durable_order_intent_ids", sa.JSON(), nullable=False),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('queued', 'calculated', 'blocked', 'generated', 'failed')",
            name="ck_paper_target_snapshot_status",
        ),
        sa.CheckConstraint(
            "cash_weight IS NULL OR (cash_weight >= 0 AND cash_weight <= 1)",
            name="ck_paper_target_snapshot_cash_weight",
        ),
        sa.ForeignKeyConstraint(["session_id"], ["supervised_paper_sessions.id"]),
        sa.ForeignKeyConstraint(["strategy_id"], ["strategies.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_paper_target_session_signal_created",
        "supervised_paper_target_snapshots",
        ["session_id", "signal_session", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_paper_target_session_signal_created",
        table_name="supervised_paper_target_snapshots",
    )
    op.drop_table("supervised_paper_target_snapshots")
