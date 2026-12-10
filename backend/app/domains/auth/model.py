from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class GoogleOAuthFlow(Base):
    __tablename__ = "google_oauth_flows"

    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    nonce_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    google_code_verifier: Mapped[str | None] = mapped_column(String(128), nullable=True)
    browser_challenge: Mapped[str] = mapped_column(String(43), nullable=False)
    intent: Mapped[str] = mapped_column(String(12), nullable=False)
    status: Mapped[str] = mapped_column(
        String(12), default="pending", server_default="pending", nullable=False,
    )
    handoff_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    verified_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    verified_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    verified_full_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    session_version: Mapped[int | None] = mapped_column(nullable=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)