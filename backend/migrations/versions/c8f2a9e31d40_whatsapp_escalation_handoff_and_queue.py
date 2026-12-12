"""whatsapp_escalation_handoff_and_queue

Revision ID: c8f2a9e31d40
Revises: b7e4c1d90f21
Create Date: 2026-12-06 05:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c8f2a9e31d40"
down_revision: Union[str, None] = "b7e4c1d90f21"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "assistant_escalation_recipients",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("notify_whatsapp", sa.Boolean(), server_default="1", nullable=False),
        sa.Column("notify_in_app", sa.Boolean(), server_default="1", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_assistant_escalation_recipients_user_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id"),
    )
    op.create_index(op.f("ix_assistant_escalation_recipients_id"), "assistant_escalation_recipients", ["id"], unique=False)
    op.create_index(op.f("ix_assistant_escalation_recipients_user_id"), "assistant_escalation_recipients", ["user_id"], unique=True)

    op.create_table(
        "assistant_human_handoffs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("customer_id", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=120), nullable=False),
        sa.Column("last_customer_message", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="active", nullable=False),
        sa.Column("escalated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("auto_resume_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
            name="fk_assistant_human_handoffs_customer_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["resolved_by_user_id"],
            ["users.id"],
            name="fk_assistant_human_handoffs_resolved_by_user_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_assistant_human_handoffs_id"), "assistant_human_handoffs", ["id"], unique=False)
    op.create_index(op.f("ix_assistant_human_handoffs_customer_id"), "assistant_human_handoffs", ["customer_id"], unique=False)
    op.create_index(op.f("ix_assistant_human_handoffs_status"), "assistant_human_handoffs", ["status"], unique=False)
    op.create_index(op.f("ix_assistant_human_handoffs_auto_resume_at"), "assistant_human_handoffs", ["auto_resume_at"], unique=False)
    op.create_index(op.f("ix_assistant_human_handoffs_resolved_by_user_id"), "assistant_human_handoffs", ["resolved_by_user_id"], unique=False)

    op.create_table(
        "whatsapp_inbound_messages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("customer_id", sa.Integer(), nullable=False),
        sa.Column("external_message_id", sa.String(length=120), nullable=True),
        sa.Column("message_type", sa.String(length=30), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
            name="fk_whatsapp_inbound_messages_customer_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_whatsapp_inbound_messages_id"), "whatsapp_inbound_messages", ["id"], unique=False)
    op.create_index(op.f("ix_whatsapp_inbound_messages_customer_id"), "whatsapp_inbound_messages", ["customer_id"], unique=False)
    op.create_index(op.f("ix_whatsapp_inbound_messages_external_message_id"), "whatsapp_inbound_messages", ["external_message_id"], unique=True)
    op.create_index(op.f("ix_whatsapp_inbound_messages_status"), "whatsapp_inbound_messages", ["status"], unique=False)
    op.create_index(op.f("ix_whatsapp_inbound_messages_received_at"), "whatsapp_inbound_messages", ["received_at"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_whatsapp_inbound_messages_received_at"), table_name="whatsapp_inbound_messages")
    op.drop_index(op.f("ix_whatsapp_inbound_messages_status"), table_name="whatsapp_inbound_messages")
    op.drop_index(op.f("ix_whatsapp_inbound_messages_external_message_id"), table_name="whatsapp_inbound_messages")
    op.drop_index(op.f("ix_whatsapp_inbound_messages_customer_id"), table_name="whatsapp_inbound_messages")
    op.drop_index(op.f("ix_whatsapp_inbound_messages_id"), table_name="whatsapp_inbound_messages")
    op.drop_table("whatsapp_inbound_messages")

    op.drop_index(op.f("ix_assistant_human_handoffs_resolved_by_user_id"), table_name="assistant_human_handoffs")
    op.drop_index(op.f("ix_assistant_human_handoffs_auto_resume_at"), table_name="assistant_human_handoffs")
    op.drop_index(op.f("ix_assistant_human_handoffs_status"), table_name="assistant_human_handoffs")
    op.drop_index(op.f("ix_assistant_human_handoffs_customer_id"), table_name="assistant_human_handoffs")
    op.drop_index(op.f("ix_assistant_human_handoffs_id"), table_name="assistant_human_handoffs")
    op.drop_table("assistant_human_handoffs")

    op.drop_index(op.f("ix_assistant_escalation_recipients_user_id"), table_name="assistant_escalation_recipients")
    op.drop_index(op.f("ix_assistant_escalation_recipients_id"), table_name="assistant_escalation_recipients")
    op.drop_table("assistant_escalation_recipients")

