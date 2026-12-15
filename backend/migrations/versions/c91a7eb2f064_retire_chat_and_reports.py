"""Retire tutor and report data, and index account changes."""

from alembic import op
import sqlalchemy as sa

revision = "c91a7eb2f064"
down_revision = "b7e3c1245fa9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("content_reports")
    op.drop_table("tutor_turns")
    op.execute("DELETE FROM ai_calls WHERE operation = 'tutor'")
    op.execute("DELETE FROM admin_actions WHERE action IN ('report_reviewed', 'report_dismissed')")
    op.create_index("ix_admin_actions_created_at_id", "admin_actions", ["created_at", "id"])


def downgrade() -> None:
    # Only the empty schemas can be restored; deleted content cannot be recovered.
    op.drop_index("ix_admin_actions_created_at_id", table_name="admin_actions")
    op.create_table(
        "tutor_turns",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("document_id", sa.Integer(), sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("question", sa.String(1000), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_tutor_turns_document_id_id", "tutor_turns", ["document_id", "id"])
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
