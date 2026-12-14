"""Add mailbox verification and single-use email actions."""

from alembic import op
import sqlalchemy as sa

revision = "d3f1c45a901b"
down_revision = "f0d11f85a807"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "email_actions",
        sa.Column("email", sa.String(255), primary_key=True),
        sa.Column("purpose", sa.String(12), primary_key=True),
        sa.Column("delivery_email", sa.String(255), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("resend_key_hash", sa.String(64), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column("session_version", sa.Integer()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("purpose IN ('register', 'reset')", name="ck_email_action_purpose"),
    )
    op.create_index("ix_email_actions_expires_at", "email_actions", ["expires_at"])
    op.create_index("ix_email_actions_user_id", "email_actions", ["user_id"])


def downgrade():
    op.drop_table("email_actions")
    op.drop_column("users", "email_verified_at")
