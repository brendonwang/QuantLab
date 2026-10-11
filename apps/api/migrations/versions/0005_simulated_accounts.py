"""Persist local simulated accounts."""

import sqlalchemy as sa
from alembic import op

revision = "0005_simulated_accounts"
down_revision = "0004_model_registry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "simulated_accounts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("initial_cash_usd", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("simulated_accounts")
