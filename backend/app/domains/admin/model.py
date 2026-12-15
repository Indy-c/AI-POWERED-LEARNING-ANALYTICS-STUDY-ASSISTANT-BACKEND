from datetime import datetime, timezone

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class AdminAction(Base):
    __tablename__ = "admin_actions"
    __table_args__ = (Index("ix_admin_actions_created_at_id", "created_at", "id"),)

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


class ServiceHealthEvent(Base):
    __tablename__ = "service_health_events"
    __table_args__ = (
        CheckConstraint("service IN ('storage', 'brevo')", name="ck_service_health_events_service"),
        CheckConstraint("elapsed_ms >= 0", name="ck_service_health_events_elapsed_ms"),
    )

    service: Mapped[str] = mapped_column(String(12), primary_key=True)
    succeeded: Mapped[bool]
    elapsed_ms: Mapped[int]
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StorageSnapshot(Base):
    __tablename__ = "storage_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)
    used_bytes: Mapped[int] = mapped_column(BigInteger)
