"""Persist supervised target optimizer diagnostics and effective inputs."""

import sqlalchemy as sa
from alembic import op

revision = "0018_supervised_target_optimizer_details"
down_revision = "0017_supervised_target_order_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "supervised_paper_target_snapshots",
        sa.Column("optimizer_diagnostics", sa.JSON(), nullable=True),
    )
    op.add_column(
        "supervised_paper_target_snapshots",
        sa.Column("optimizer_inputs", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("supervised_paper_target_snapshots", "optimizer_inputs")
    op.drop_column("supervised_paper_target_snapshots", "optimizer_diagnostics")
