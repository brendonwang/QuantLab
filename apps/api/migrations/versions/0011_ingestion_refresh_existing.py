"""Persist explicit full-range market-data refresh requests."""

import sqlalchemy as sa
from alembic import op

revision = "0011_ingestion_refresh_existing"
down_revision = "0010_local_paper_risk_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "market_data_ingestion_jobs",
        sa.Column("refresh_existing", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("market_data_ingestion_jobs", "refresh_existing")
