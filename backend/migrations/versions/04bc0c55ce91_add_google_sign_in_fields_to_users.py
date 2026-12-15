"""Add Google sign-in fields to users

Revision ID: 04bc0c55ce91
Revises: 45dd620b033a
Create Date: 2026-12-10 20:08:48.989121

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '04bc0c55ce91'
down_revision: Union[str, Sequence[str], None] = '45dd620b033a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(sa.Column("google_subject", sa.String(255), nullable=True))
        batch_op.alter_column("hashed_password", existing_type=sa.String(255), nullable=True)
        batch_op.create_unique_constraint("uq_users_google_subject", ["google_subject"])
        batch_op.create_check_constraint(
            "ck_users_has_sign_in_method",
            "hashed_password IS NOT NULL OR google_subject IS NOT NULL",
        )

    op.create_index(
        "uq_users_email_lower",
        "users",
        [sa.text("lower(email)")],
        unique=True,
    )

def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("This downgrade needs a database connection to check for linked accounts.")

    linked_user = op.get_bind().scalar(
        sa.text("SELECT 1 FROM users WHERE google_subject IS NOT NULL LIMIT 1")
    )
    if linked_user is not None:
        raise RuntimeError("Cannot downgrade while users have Google accounts connected.")

    op.drop_index("uq_users_email_lower", table_name="users")
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_constraint("ck_users_has_sign_in_method", type_="check")
        batch_op.drop_constraint("uq_users_google_subject", type_="unique")
        batch_op.drop_column("google_subject")
        batch_op.alter_column("hashed_password", existing_type=sa.String(255), nullable=False)
