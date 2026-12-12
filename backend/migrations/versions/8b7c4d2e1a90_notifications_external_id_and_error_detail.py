"""notifications_external_id_and_error_detail

Revision ID: 8b7c4d2e1a90
Revises: 4e8b2c1a9f01
Create Date: 2026-12-02 21:03:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "8b7c4d2e1a90"
down_revision: Union[str, None] = "4e8b2c1a9f01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("notifications", schema=None) as batch_op:
        batch_op.add_column(sa.Column("external_message_id", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("error_detail", sa.Text(), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_notifications_external_message_id"),
            ["external_message_id"],
            unique=True,
        )


def downgrade() -> None:
    with op.batch_alter_table("notifications", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_notifications_external_message_id"))
        batch_op.drop_column("error_detail")
        batch_op.drop_column("external_message_id")

