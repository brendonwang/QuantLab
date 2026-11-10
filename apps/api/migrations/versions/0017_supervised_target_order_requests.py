"""Persist planned requests for exact durable intent matching."""

import sqlalchemy as sa
from alembic import op

revision = "0017_supervised_target_order_requests"
down_revision = "0016_supervised_paper_target_snapshots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "supervised_paper_target_snapshots",
        sa.Column("planned_order_requests", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("supervised_paper_target_snapshots", "planned_order_requests")
