"""Store immutable training dataset manifests by canonical content hash."""

import sqlalchemy as sa
from alembic import op

revision = "0009_training_dataset_manifests"
down_revision = "0008_market_data_ingestion_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "training_dataset_manifests",
        sa.Column("sha256", sa.String(length=64), primary_key=True),
        sa.Column("manifest_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("length(sha256) = 64", name="ck_training_dataset_manifest_sha256"),
    )
    op.create_table(
        "imported_training_results",
        sa.Column("artifact_id", sa.String(length=64), primary_key=True),
        sa.Column("dataset_manifest_sha256", sa.String(length=64), nullable=False),
        sa.Column("record_json", sa.Text(), nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["dataset_manifest_sha256"], ["training_dataset_manifests.sha256"]
        ),
        sa.CheckConstraint(
            "length(artifact_id) = 64", name="ck_imported_training_result_artifact_id"
        ),
    )


def downgrade() -> None:
    op.drop_table("imported_training_results")
    op.drop_table("training_dataset_manifests")
