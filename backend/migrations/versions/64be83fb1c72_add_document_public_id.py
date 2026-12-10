"""Add public UUIDs without changing document primary keys.

Revision ID: 64be83fb1c72
Revises: f0d11f85a807
"""

from uuid import uuid4

import sqlalchemy as sa
from alembic import op


revision = "64be83fb1c72"
down_revision = "f0d11f85a807"
branch_labels = None
depends_on = None

CONSTRAINT = "uq_documents_public_id"


def upgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '5s'")
        op.execute("SET LOCAL statement_timeout = '60s'")
        # Set the default separately so adding the column does not rewrite the table.
        op.add_column("documents", sa.Column("public_id", sa.Uuid(), nullable=True))
        op.alter_column("documents", "public_id", server_default=sa.text("gen_random_uuid()"))
        op.execute("UPDATE documents SET public_id = gen_random_uuid() WHERE public_id IS NULL")
        op.alter_column("documents", "public_id", nullable=False)
        op.create_unique_constraint(CONSTRAINT, "documents", ["public_id"])
        return

    op.add_column("documents", sa.Column("public_id", sa.Uuid(), nullable=True))
    documents = sa.table("documents", sa.column("id", sa.Integer()), sa.column("public_id", sa.Uuid()))
    for document_id in connection.scalars(sa.select(documents.c.id)).all():
        connection.execute(
            documents.update().where(documents.c.id == document_id).values(public_id=uuid4())
        )
    with op.batch_alter_table("documents") as batch:
        batch.alter_column("public_id", existing_type=sa.Uuid(), nullable=False)
        batch.create_unique_constraint(CONSTRAINT, ["public_id"])


def downgrade() -> None:
    with op.batch_alter_table("documents") as batch:
        batch.drop_constraint(CONSTRAINT, type_="unique")
        batch.drop_column("public_id")
