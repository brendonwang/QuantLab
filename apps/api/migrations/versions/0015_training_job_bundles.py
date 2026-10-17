"""Register immutable validated training-job bundles."""

import sqlalchemy as sa
from alembic import op

revision = "0015_training_job_bundles"
down_revision = "0014_supervised_paper_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "training_job_bundles",
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("job_json", sa.Text(), nullable=False),
        sa.Column("dataset_manifest_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["dataset_manifest_sha256"], ["training_dataset_manifests.sha256"]),
        sa.PrimaryKeyConstraint("sha256"),
        sa.CheckConstraint("length(sha256) = 64", name="ck_training_job_bundle_sha256"),
    )
    with op.batch_alter_table("experiment_runs") as batch:
        batch.add_column(sa.Column("training_job_sha256", sa.String(length=64), nullable=True))
        batch.create_foreign_key(
            "fk_experiment_runs_training_job_sha256",
            "training_job_bundles",
            ["training_job_sha256"],
            ["sha256"],
        )


def downgrade() -> None:
    with op.batch_alter_table("experiment_runs") as batch:
        batch.drop_constraint("fk_experiment_runs_training_job_sha256", type_="foreignkey")
        batch.drop_column("training_job_sha256")
    op.drop_table("training_job_bundles")
