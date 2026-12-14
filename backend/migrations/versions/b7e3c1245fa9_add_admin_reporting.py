"""Add consented content reports, admin audit metadata, and AI telemetry."""

import sqlalchemy as sa
from alembic import op

revision = "b7e3c1245fa9"
down_revision = "a92b684df127"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "content_reports",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reporter_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("document_id", sa.Integer(), sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tutor_turn_id", sa.Integer(), sa.ForeignKey("tutor_turns.id", ondelete="CASCADE")),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("evidence_choice", sa.String(10)),
        sa.Column("evidence_text", sa.Text()),
        sa.Column("evidence_page", sa.Integer()),
        sa.Column("status", sa.String(10), server_default="pending", nullable=False),
        sa.Column("decision_reason", sa.Text()),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(evidence_choice IS NULL AND evidence_text IS NULL AND evidence_page IS NULL) OR "
            "(evidence_choice IS NOT NULL AND tutor_turn_id IS NOT NULL AND evidence_text IS NOT NULL AND "
            "((evidence_choice = 'answer' AND evidence_page IS NULL) OR "
            "(evidence_choice = 'source' AND evidence_page IS NOT NULL AND evidence_page > 0)))",
            name="ck_content_reports_evidence",
        ),
        sa.CheckConstraint(
            "(status = 'pending' AND decision_reason IS NULL AND decided_at IS NULL) OR "
            "(status IN ('reviewed', 'dismissed') AND decision_reason IS NOT NULL AND decided_at IS NOT NULL)",
            name="ck_content_reports_decision",
        ),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_content_reports_reporter_id_id", "content_reports", ["reporter_id", "id"])
    op.create_index("ix_content_reports_status_id", "content_reports", ["status", "id"])
    op.create_index("ix_content_reports_document_id", "content_reports", ["document_id"])
    op.create_index("ix_content_reports_tutor_turn_id", "content_reports", ["tutor_turn_id"])

    op.create_table(
        "admin_actions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("admin_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_admin_actions_admin_id", "admin_actions", ["admin_id"])

    op.create_table(
        "ai_calls",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("succeeded", sa.Boolean(), nullable=False),
        sa.Column("elapsed_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("elapsed_ms >= 0", name="ck_ai_calls_elapsed_ms"),
    )
    op.create_index("ix_ai_calls_created_at", "ai_calls", ["created_at"])


def downgrade() -> None:
    op.drop_table("ai_calls")
    op.drop_table("admin_actions")
    op.drop_table("content_reports")
