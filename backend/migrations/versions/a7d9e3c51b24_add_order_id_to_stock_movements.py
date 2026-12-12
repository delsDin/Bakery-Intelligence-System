"""Ajout de la colonne order_id indexée sur stock_movements pour relier déstockage et réintégration.

Revision ID: a7d9e3c51b24
Revises: f4c8e6b31a92
Create Date: 2026-12-11 09:45:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "a7d9e3c51b24"
down_revision: str | Sequence[str] | None = "f4c8e6b31a92"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Ajoute la clé étrangère order_id et son index sur stock_movements."""
    with op.batch_alter_table("stock_movements") as batch_op:
        batch_op.add_column(sa.Column("order_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_stock_movements_order_id",
            "orders",
            ["order_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index("ix_stock_movements_order_id", ["order_id"], unique=False)


def downgrade() -> None:
    """Supprime la clé étrangère order_id et son index sur stock_movements."""
    with op.batch_alter_table("stock_movements") as batch_op:
        batch_op.drop_index("ix_stock_movements_order_id")
        batch_op.drop_constraint("fk_stock_movements_order_id", type_="foreignkey")
        batch_op.drop_column("order_id")

