"""Persist feature and eligibility availability provenance for experiments."""

import sqlalchemy as sa
from alembic import op

revision = "0019_experiment_input_availability"
down_revision = "0018_supervised_target_optimizer_details"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("experiment_runs", sa.Column("feature_availability", sa.JSON(), nullable=True))
    op.add_column(
        "experiment_runs", sa.Column("eligibility_availability", sa.JSON(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("experiment_runs", "eligibility_availability")
    op.drop_column("experiment_runs", "feature_availability")
