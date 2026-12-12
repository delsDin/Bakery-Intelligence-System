"""whatsapp_hybrid_llm_settings

Revision ID: e5c7d9a14b32
Revises: a1f8e3b92c64
Create Date: 2026-12-04 12:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e5c7d9a14b32"
down_revision: Union[str, None] = "a1f8e3b92c64"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("shop_settings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("whatsapp_llm_enabled", sa.Boolean(), server_default="0", nullable=False)
        )
        batch_op.add_column(
            sa.Column("whatsapp_rule_assistant_enabled", sa.Boolean(), server_default="1", nullable=False)
        )
        batch_op.add_column(
            sa.Column(
                "whatsapp_llm_primary_provider",
                sa.String(length=30),
                server_default="gemini",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "whatsapp_llm_fallback_order",
                sa.String(length=120),
                server_default="gemini,openai,anthropic,custom",
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column("whatsapp_llm_timeout_seconds", sa.Integer(), server_default="8", nullable=False)
        )
        batch_op.create_check_constraint(
            "ck_shop_settings_whatsapp_llm_timeout_range",
            "whatsapp_llm_timeout_seconds >= 1 AND whatsapp_llm_timeout_seconds <= 30",
        )


def downgrade() -> None:
    with op.batch_alter_table("shop_settings", schema=None) as batch_op:
        batch_op.drop_constraint("ck_shop_settings_whatsapp_llm_timeout_range", type_="check")
        batch_op.drop_column("whatsapp_llm_timeout_seconds")
        batch_op.drop_column("whatsapp_llm_fallback_order")
        batch_op.drop_column("whatsapp_llm_primary_provider")
        batch_op.drop_column("whatsapp_rule_assistant_enabled")
        batch_op.drop_column("whatsapp_llm_enabled")

