"""Contrainte SQL price_delta >= 0 sur product_options.

Revision ID: a8d4e1f92c10
Revises: f7c2a9d41e03
Create Date: 2026-12-10 09:05:00.000000
"""

from typing import Sequence, Union

from alembic import op


revision: str = "a8d4e1f92c10"
down_revision: Union[str, Sequence[str], None] = "f7c2a9d41e03"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Assainit d'éventuelles valeurs négatives puis ajoute CHECK (price_delta >= 0)."""
    op.execute("UPDATE product_options SET price_delta = 0 WHERE price_delta < 0")
    with op.batch_alter_table("product_options") as batch_op:
        batch_op.create_check_constraint(
            "ck_product_options_price_delta_non_negative",
            "price_delta >= 0",
        )


def downgrade() -> None:
    """Retire la contrainte sur product_options.price_delta."""
    with op.batch_alter_table("product_options") as batch_op:
        batch_op.drop_constraint("ck_product_options_price_delta_non_negative", type_="check")
