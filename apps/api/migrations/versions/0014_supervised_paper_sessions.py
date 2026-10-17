"""Persist supervised local simulated-paper sessions."""

import sqlalchemy as sa
from alembic import op

revision = "0014_supervised_paper_sessions"
down_revision = "0013_backtest_progress"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "supervised_paper_sessions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("account_id", sa.String(length=36), nullable=False),
        sa.Column("strategy_id", sa.Integer(), nullable=False),
        sa.Column("strategy_version", sa.Integer(), nullable=False),
        sa.Column("strategy_name", sa.String(length=200), nullable=False),
        sa.Column("strategy_config", sa.JSON(), nullable=False),
        sa.Column("model_registration", sa.JSON(), nullable=True),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("data_source", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("process_id", sa.Integer(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("connection_state", sa.String(length=20), nullable=False),
        sa.Column("risk_limits", sa.JSON(), nullable=False),
        sa.Column("last_reconciliation_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pending_signal_session", sa.Date(), nullable=True),
        sa.Column("last_signal_session", sa.Date(), nullable=True),
        sa.Column("last_signal_status", sa.String(length=20), nullable=False),
        sa.Column("last_signal_order_ids", sa.JSON(), nullable=False),
        sa.Column("last_signal_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_risk_outcome", sa.String(length=20), nullable=False),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "mode = 'local_simulated'", name="ck_supervised_paper_sessions_mode"
        ),
        sa.CheckConstraint(
            "data_source = 'replayed_bars'",
            name="ck_supervised_paper_sessions_data_source",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'stopped', 'interrupted', 'failed')",
            name="ck_supervised_paper_sessions_status",
        ),
        sa.CheckConstraint(
            "last_signal_status IN ('idle', 'queued', 'generated', 'blocked', 'failed')",
            name="ck_supervised_paper_sessions_signal_status",
        ),
        sa.CheckConstraint(
            "last_risk_outcome IN ('not_run', 'passed', 'blocked', 'not_applicable')",
            name="ck_supervised_paper_sessions_risk_outcome",
        ),
        sa.ForeignKeyConstraint(["account_id"], ["simulated_accounts.id"]),
        sa.ForeignKeyConstraint(["strategy_id"], ["strategies.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_supervised_paper_sessions_account_status",
        "supervised_paper_sessions",
        ["account_id", "status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_supervised_paper_sessions_account_status",
        table_name="supervised_paper_sessions",
    )
    op.drop_table("supervised_paper_sessions")
