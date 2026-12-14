from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ContentReport(Base):
    __tablename__ = "content_reports"
    __table_args__ = (
        CheckConstraint(
            "(evidence_choice IS NULL AND evidence_text IS NULL AND evidence_page IS NULL) OR "
            "(evidence_choice IS NOT NULL AND tutor_turn_id IS NOT NULL AND evidence_text IS NOT NULL AND "
            "((evidence_choice = 'answer' AND evidence_page IS NULL) OR "
            "(evidence_choice = 'source' AND evidence_page IS NOT NULL AND evidence_page > 0)))",
            name="ck_content_reports_evidence",
        ),
        CheckConstraint(
            "(status = 'pending' AND decision_reason IS NULL AND decided_at IS NULL) OR "
            "(status IN ('reviewed', 'dismissed') AND decision_reason IS NOT NULL AND decided_at IS NOT NULL)",
            name="ck_content_reports_decision",
        ),
        Index("ix_content_reports_reporter_id_id", "reporter_id", "id"),
        Index("ix_content_reports_status_id", "status", "id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    reporter_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    tutor_turn_id: Mapped[int | None] = mapped_column(ForeignKey("tutor_turns.id", ondelete="CASCADE"), index=True)
    category: Mapped[str] = mapped_column(String(32))
    note: Mapped[str] = mapped_column(Text)
    evidence_choice: Mapped[str | None] = mapped_column(String(10))
    evidence_text: Mapped[str | None] = mapped_column(Text)
    evidence_page: Mapped[int | None]
    status: Mapped[str] = mapped_column(String(10), default="pending", server_default="pending")
    decision_reason: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AdminAction(Base):
    __tablename__ = "admin_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    admin_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    action: Mapped[str] = mapped_column(String(24))
    target_id: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AICall(Base):
    __tablename__ = "ai_calls"
    __table_args__ = (
        CheckConstraint("elapsed_ms >= 0", name="ck_ai_calls_elapsed_ms"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    operation: Mapped[str] = mapped_column(String(32))
    succeeded: Mapped[bool]
    elapsed_ms: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)
