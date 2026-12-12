"""P2 customers : préférences/consentement canal, GPS/défaut unique adresses et retry_count notifications.

Revision ID: f4c8e6b31a92
Revises: e3b7d5a29f41
Create Date: 2026-12-10 20:42:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f4c8e6b31a92"
down_revision: Union[str, Sequence[str], None] = "e3b7d5a29f41"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Ajoute les colonnes P2 sur customers, customer_addresses et notifications."""
    op.add_column("customers", sa.Column("preferred_channel", sa.String(length=20), nullable=True))
    op.add_column(
        "customers",
        sa.Column("marketing_opt_in", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "customers",
        sa.Column("whatsapp_opt_in", sa.Boolean(), nullable=False, server_default=sa.true()),
    )

    op.add_column("customer_addresses", sa.Column("latitude", sa.Float(), nullable=True))
    op.add_column("customer_addresses", sa.Column("longitude", sa.Float(), nullable=True))
    # Normalise d'éventuelles adresses par défaut multiples préexistantes avant création de l'index unique
    op.execute(
        sa.text(
            """
            UPDATE customer_addresses
            SET is_default = FALSE
            WHERE is_default = TRUE
              AND id NOT IN (
                  SELECT MAX(id) FROM customer_addresses WHERE is_default = TRUE GROUP BY customer_id
              )
            """
        )
    )
    op.create_index(
        "uq_customer_addresses_one_default",
        "customer_addresses",
        ["customer_id"],
        unique=True,
        postgresql_where=sa.text("is_default = true"),
        sqlite_where=sa.text("is_default = 1"),
    )

    op.add_column(
        "notifications",
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    """Supprime les colonnes et index P2."""
    op.drop_column("notifications", "retry_count")
    op.drop_index("uq_customer_addresses_one_default", table_name="customer_addresses")
    op.drop_column("customer_addresses", "longitude")
    op.drop_column("customer_addresses", "latitude")
    op.drop_column("customers", "whatsapp_opt_in")
    op.drop_column("customers", "marketing_opt_in")
    op.drop_column("customers", "preferred_channel")

