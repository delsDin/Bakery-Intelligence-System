"""payment_provider_fields

Revision ID: d7a3f5c82e14
Revises: 9c4e1a7b3d20
Create Date: 2026-12-02 23:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d7a3f5c82e14"
down_revision: Union[str, None] = "9c4e1a7b3d20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("payments", schema=None) as batch_op:
        batch_op.add_column(sa.Column("provider_name", sa.String(length=50), nullable=True))
        batch_op.add_column(sa.Column("provider_transaction_id", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("checkout_url", sa.String(length=500), nullable=True))
        batch_op.add_column(sa.Column("provider_error", sa.Text(), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_payments_provider_transaction_id"),
            ["provider_transaction_id"],
            unique=True,
        )


def downgrade() -> None:
    with op.batch_alter_table("payments", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_payments_provider_transaction_id"))
        batch_op.drop_column("provider_error")
        batch_op.drop_column("checkout_url")
        batch_op.drop_column("provider_transaction_id")
        batch_op.drop_column("provider_name")

