"""Persist measurable backtest session progress."""

import sqlalchemy as sa
from alembic import op

revision = "0013_backtest_progress"
down_revision = "0012_ingestion_rights_review"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "backtest_jobs",
        sa.Column("phase", sa.String(length=20), nullable=False, server_default="queued"),
    )
    op.add_column(
        "backtest_jobs",
        sa.Column("completed_sessions", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("backtest_jobs", sa.Column("total_sessions", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("backtest_jobs", "total_sessions")
    op.drop_column("backtest_jobs", "completed_sessions")
    op.drop_column("backtest_jobs", "phase")
