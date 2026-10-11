"""Persist idempotent broker order intents."""

import sqlalchemy as sa
from alembic import op

revision = "0006_broker_order_intents"
down_revision = "0005_simulated_accounts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "broker_order_intents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("broker_mode", sa.String(length=32), nullable=False),
        sa.Column("broker_account_id", sa.String(length=128), nullable=False),
        sa.Column("client_order_id", sa.String(length=128), nullable=False),
        sa.Column("request", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("snapshot", sa.JSON()),
        sa.UniqueConstraint("broker_mode", "broker_account_id", "client_order_id"),
    )


def downgrade() -> None:
    op.drop_table("broker_order_intents")
