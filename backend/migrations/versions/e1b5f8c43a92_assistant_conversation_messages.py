"""assistant_conversation_messages

Revision ID: e1b5f8c43a92
Revises: d9a3e7f52c18
Create Date: 2026-12-06 10:25:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e1b5f8c43a92"
down_revision: Union[str, None] = "d9a3e7f52c18"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "assistant_conversation_messages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("customer_id", sa.Integer(), nullable=False),
        sa.Column("channel", sa.String(length=30), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
            name="fk_assistant_conversation_messages_customer_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_assistant_conversation_messages_id"), "assistant_conversation_messages", ["id"], unique=False)
    op.create_index(op.f("ix_assistant_conversation_messages_customer_id"), "assistant_conversation_messages", ["customer_id"], unique=False)
    op.create_index(op.f("ix_assistant_conversation_messages_channel"), "assistant_conversation_messages", ["channel"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_assistant_conversation_messages_channel"), table_name="assistant_conversation_messages")
    op.drop_index(op.f("ix_assistant_conversation_messages_customer_id"), table_name="assistant_conversation_messages")
    op.drop_index(op.f("ix_assistant_conversation_messages_id"), table_name="assistant_conversation_messages")
    op.drop_table("assistant_conversation_messages")

