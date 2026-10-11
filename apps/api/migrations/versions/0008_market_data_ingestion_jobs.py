"""Persist market-data ingestion jobs without provider credentials."""

import sqlalchemy as sa
from alembic import op

revision = "0008_market_data_ingestion_jobs"
down_revision = "0007_broker_emergency_stops"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "market_data_ingestion_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("symbol", sa.String(length=16), nullable=False),
        sa.Column("start", sa.Date(), nullable=False),
        sa.Column("end", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.String(length=200), nullable=True),
        sa.Column("row_count", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_market_data_ingestion_jobs_status_id",
        "market_data_ingestion_jobs",
        ["status", "id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_market_data_ingestion_jobs_status_id",
        table_name="market_data_ingestion_jobs",
    )
    op.drop_table("market_data_ingestion_jobs")
