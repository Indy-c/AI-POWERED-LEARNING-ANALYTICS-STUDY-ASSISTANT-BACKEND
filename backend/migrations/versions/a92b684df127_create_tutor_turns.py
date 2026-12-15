"""Create the document-owned PDF tutor transcript."""

from alembic import op
import sqlalchemy as sa

revision = "a92b684df127"
down_revision = "d3f1c45a901b"
branch_labels = None
depends_on = None


def upgrade() -> None:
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


def downgrade() -> None:
    op.drop_index("ix_tutor_turns_document_id_id", table_name="tutor_turns")
    op.drop_table("tutor_turns")
