"""Bind ingestion jobs to their structured provider rights review."""

import sqlalchemy as sa
from alembic import op

revision = "0012_ingestion_rights_review"
down_revision = "0011_ingestion_refresh_existing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "market_data_ingestion_jobs",
        sa.Column("rights_review", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("market_data_ingestion_jobs", "rights_review")
