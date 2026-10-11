"""Persist per-account broker emergency stops."""

import sqlalchemy as sa
from alembic import op

revision = "0007_broker_emergency_stops"
down_revision = "0006_broker_order_intents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "broker_emergency_stops",
        sa.Column("broker_mode", sa.String(length=32), primary_key=True),
        sa.Column("broker_account_id", sa.String(length=128), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("broker_emergency_stops")
