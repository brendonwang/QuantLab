"""Persist the local simulated-paper symbol exposure limit."""

import sqlalchemy as sa
from alembic import op

revision = "0010_local_paper_risk_settings"
down_revision = "0009_training_dataset_manifests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "local_paper_risk_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("max_symbol_weight", sa.Float(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_local_paper_risk_settings_singleton"),
        sa.CheckConstraint(
            "max_symbol_weight >= 0 AND max_symbol_weight <= 0.2",
            name="ck_local_paper_risk_settings_max_symbol_weight",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.execute(
        sa.text(
            "INSERT INTO local_paper_risk_settings (id, max_symbol_weight) VALUES (1, 0.2)"
        )
    )


def downgrade() -> None:
    op.drop_table("local_paper_risk_settings")
