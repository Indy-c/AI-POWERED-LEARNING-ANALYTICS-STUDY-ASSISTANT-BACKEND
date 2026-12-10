"""Create Google OAuth flows table

Revision ID: f0d11f85a807
Revises: 04bc0c55ce91
Create Date: 2026-12-11 00:29:44.155974

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f0d11f85a807'
down_revision: Union[str, Sequence[str], None] = '04bc0c55ce91'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "google_oauth_flows",
        sa.Column("state_hash", sa.String(64), primary_key=True),
        sa.Column("nonce_hash", sa.String(64), nullable=False),
        sa.Column("google_code_verifier", sa.String(128), nullable=True),
        sa.Column("browser_challenge", sa.String(43), nullable=False),
        sa.Column("intent", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), server_default="pending", nullable=False),
        sa.Column("handoff_hash", sa.String(64), nullable=True),
        sa.Column("verified_subject", sa.String(255), nullable=True),
        sa.Column("verified_email", sa.String(255), nullable=True),
        sa.Column("verified_full_name", sa.String(150), nullable=True),
        sa.Column("session_version", sa.Integer(), nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("handoff_hash", name="uq_google_oauth_flows_handoff_hash"),
    )
    op.create_index("ix_google_oauth_flows_expires_at", "google_oauth_flows", ["expires_at"])


def downgrade() -> None:
    op.drop_table("google_oauth_flows")