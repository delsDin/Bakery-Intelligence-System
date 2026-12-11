"""Ajout de la colonne phone_verified_at sur customers pour la vérification OTP.

Revision ID: d2a9c4f18e73
Revises: c1f8b3e94a55
Create Date: 2026-12-10 19:35:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d2a9c4f18e73"
down_revision: Union[str, Sequence[str], None] = "c1f8b3e94a55"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Ajoute la date de vérification téléphonique OTP sur la table customers."""
    op.add_column(
        "customers",
        sa.Column("phone_verified_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """Supprime la colonne phone_verified_at de la table customers."""
    op.drop_column("customers", "phone_verified_at")

