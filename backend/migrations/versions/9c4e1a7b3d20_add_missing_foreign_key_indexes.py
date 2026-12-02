"""add_missing_foreign_key_indexes

Revision ID: 9c4e1a7b3d20
Revises: 8b7c4d2e1a90
Create Date: 2026-12-02 21:16:00.000000

"""
from typing import Sequence, Union

from alembic import op


revision: str = "9c4e1a7b3d20"
down_revision: Union[str, None] = "8b7c4d2e1a90"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(op.f("ix_expenses_recorded_by_user_id"), "expenses", ["recorded_by_user_id"], unique=False)
    op.create_index(op.f("ix_notifications_order_id"), "notifications", ["order_id"], unique=False)
    op.create_index(op.f("ix_orders_created_by_user_id"), "orders", ["created_by_user_id"], unique=False)
    op.create_index(op.f("ix_orders_promotion_id"), "orders", ["promotion_id"], unique=False)
    op.create_index(op.f("ix_payments_recorded_by_user_id"), "payments", ["recorded_by_user_id"], unique=False)
    op.create_index(op.f("ix_purchases_expense_id"), "purchases", ["expense_id"], unique=False)
    op.create_index(op.f("ix_purchases_recorded_by_user_id"), "purchases", ["recorded_by_user_id"], unique=False)
    op.create_index(op.f("ix_referrals_triggered_order_id"), "referrals", ["triggered_order_id"], unique=False)
    op.create_index(op.f("ix_stock_movements_user_id"), "stock_movements", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_stock_movements_user_id"), table_name="stock_movements")
    op.drop_index(op.f("ix_referrals_triggered_order_id"), table_name="referrals")
    op.drop_index(op.f("ix_purchases_recorded_by_user_id"), table_name="purchases")
    op.drop_index(op.f("ix_purchases_expense_id"), table_name="purchases")
    op.drop_index(op.f("ix_payments_recorded_by_user_id"), table_name="payments")
    op.drop_index(op.f("ix_orders_promotion_id"), table_name="orders")
    op.drop_index(op.f("ix_orders_created_by_user_id"), table_name="orders")
    op.drop_index(op.f("ix_notifications_order_id"), table_name="notifications")
    op.drop_index(op.f("ix_expenses_recorded_by_user_id"), table_name="expenses")

