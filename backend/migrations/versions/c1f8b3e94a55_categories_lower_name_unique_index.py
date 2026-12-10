"""Index unique insensible à la casse sur categories(lower(name)).

Revision ID: c1f8b3e94a55
Revises: b9e5f2a81d22
Create Date: 2026-12-10 17:42:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c1f8b3e94a55"
down_revision: Union[str, Sequence[str], None] = "b9e5f2a81d22"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Ajoute un index unique SQL sur lower(name) pour garantir l'unicité atomique."""
    op.create_index(
        "uq_categories_name_lower",
        "categories",
        [sa.text("lower(name)")],
        unique=True,
    )


def downgrade() -> None:
    """Supprime l'index unique insensible à la casse sur categories(lower(name))."""
    op.drop_index("uq_categories_name_lower", table_name="categories")
