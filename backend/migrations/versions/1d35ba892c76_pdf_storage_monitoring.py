"""Track measured PDF sizes, complete snapshots and latest service evidence."""

from alembic import op
import sqlalchemy as sa


revision = "1d35ba892c76"
down_revision = "c91a7eb2f064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("file_size_bytes", sa.BigInteger(), nullable=True))
    op.create_table(
        "storage_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("measured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_bytes", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_storage_snapshots_measured_at", "storage_snapshots", ["measured_at"])
    op.create_table(
        "service_health_events",
        sa.Column("service", sa.String(12), primary_key=True),
        sa.Column("succeeded", sa.Boolean(), nullable=False),
        sa.Column("elapsed_ms", sa.Integer(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("service IN ('storage', 'brevo')", name="ck_service_health_events_service"),
        sa.CheckConstraint("elapsed_ms >= 0", name="ck_service_health_events_elapsed_ms"),
    )


def downgrade() -> None:
    op.drop_table("service_health_events")
    op.drop_table("storage_snapshots")
    op.drop_column("documents", "file_size_bytes")
