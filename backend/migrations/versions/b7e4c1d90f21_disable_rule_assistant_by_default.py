"""disable_rule_assistant_by_default

Revision ID: b7e4c1d90f21
Revises: e5c7d9a14b32
Create Date: 2026-12-06 04:45:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b7e4c1d90f21"
down_revision: Union[str, None] = "e5c7d9a14b32"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("shop_settings", schema=None) as batch_op:
        batch_op.alter_column(
            "whatsapp_rule_assistant_enabled",
            existing_type=sa.Boolean(),
            existing_nullable=False,
            server_default="0",
        )


def downgrade() -> None:
    with op.batch_alter_table("shop_settings", schema=None) as batch_op:
        batch_op.alter_column(
            "whatsapp_rule_assistant_enabled",
            existing_type=sa.Boolean(),
            existing_nullable=False,
            server_default="1",
        )

