"""add user session version

Revision ID: 45dd620b033a
Revises: e6af9e0cd31b
Create Date: 2026-12-09 22:45:17.726618

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '45dd620b033a'
down_revision: Union[str, Sequence[str], None] = 'e6af9e0cd31b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("session_version", sa.Integer(), server_default="0", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("users", "session_version")