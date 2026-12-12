"""whatsapp_min_delay_and_delivery_coords

Revision ID: d9a3e7f52c18
Revises: c8f2a9e31d40
Create Date: 2026-12-06 09:58:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d9a3e7f52c18"
down_revision: Union[str, None] = "c8f2a9e31d40"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("shop_settings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("whatsapp_enforce_min_delay", sa.Boolean(), server_default="0", nullable=False)
        )

    with op.batch_alter_table("deliveries", schema=None) as batch_op:
        batch_op.add_column(sa.Column("destination_latitude", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("destination_longitude", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("deliveries", schema=None) as batch_op:
        batch_op.drop_column("destination_longitude")
        batch_op.drop_column("destination_latitude")

    with op.batch_alter_table("shop_settings", schema=None) as batch_op:
        batch_op.drop_column("whatsapp_enforce_min_delay")

