"""Add immutable model registrations and activation history."""

import sqlalchemy as sa
from alembic import op

revision = "0004_model_registry"
down_revision = "0003_experiment_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_registrations",
        sa.Column("artifact_id", sa.String(length=64), nullable=False),
        sa.Column("target", sa.String(length=64), nullable=False),
        sa.Column("model_type", sa.String(length=24), nullable=False),
        sa.Column("bundle_version", sa.String(length=128), nullable=False),
        sa.Column("feature_columns", sa.JSON(), nullable=False),
        sa.Column("validation_mse", sa.Float(), nullable=False),
        sa.Column("registry_version", sa.Integer(), nullable=False),
        sa.Column("provenance_verified", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("artifact_id"),
        sa.UniqueConstraint("target", "registry_version"),
    )
    op.create_table(
        "model_activations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("target", sa.String(length=64), nullable=False),
        sa.Column("artifact_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["artifact_id"], ["model_registrations.artifact_id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_model_activations_target_id", "model_activations", ["target", "id"])


def downgrade() -> None:
    op.drop_index("ix_model_activations_target_id", table_name="model_activations")
    op.drop_table("model_activations")
    op.drop_table("model_registrations")
