"""Ajout du drapeau de visibilité publique is_public sur promotions.

Revision ID: c2e4f8a19b37
Revises: a7d9e3c51b24
Create Date: 2026-12-11 10:45:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "c2e4f8a19b37"
down_revision: str | Sequence[str] | None = "a7d9e3c51b24"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Ajoute la colonne indexée is_public et masque les coupons individuels de parrainage."""
    with op.batch_alter_table("promotions") as batch_op:
        batch_op.add_column(
            sa.Column("is_public", sa.Boolean(), nullable=False, server_default=sa.true())
        )
        batch_op.create_index("ix_promotions_is_public", ["is_public"], unique=False)

    op.execute(
        sa.text("UPDATE promotions SET is_public = :val WHERE code LIKE 'PARRAIN-%'").bindparams(
            val=False
        )
    )


def downgrade() -> None:
    """Supprime la colonne is_public et son index sur promotions."""
    with op.batch_alter_table("promotions") as batch_op:
        batch_op.drop_index("ix_promotions_is_public")
        batch_op.drop_column("is_public")

