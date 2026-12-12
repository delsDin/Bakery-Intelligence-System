"""Ajout de reference_image_url sur order_items pour les photos modèles sur mesure.

Revision ID: f7c2a9d41e03
Revises: e1b5f8c43a92
Create Date: 2026-12-08 21:45:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f7c2a9d41e03"
down_revision: Union[str, Sequence[str], None] = "e1b5f8c43a92"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Ajoute la colonne reference_image_url à order_items."""
    op.add_column("order_items", sa.Column("reference_image_url", sa.String(length=500), nullable=True))


def downgrade() -> None:
    """Retire la colonne reference_image_url de order_items."""
    op.drop_column("order_items", "reference_image_url")

