"""Index unique insensible à la casse sur le nom des zones de livraison.

Revision ID: e5a7c1d39f24
Revises: d4f6a9b28e13
Create Date: 2026-12-12 06:45:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e5a7c1d39f24"
down_revision: Union[str, Sequence[str], None] = "d4f6a9b28e13"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Nettoie les doublons de casse existants puis crée uq_delivery_zones_name_lower."""
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, name FROM delivery_zones ORDER BY id ASC")
    ).fetchall()

    seen_lower: set[str] = set()
    updates: list[tuple[int, str]] = []
    for zone_id, raw_name in rows:
        zid = int(zone_id)
        cleaned = str(raw_name).strip() or f"Zone {zid}"
        candidate = cleaned[:120]
        if candidate.lower() in seen_lower:
            suffix = f" ({zid})"
            candidate = f"{cleaned[: 120 - len(suffix)]}{suffix}"
        seen_lower.add(candidate.lower())
        if candidate != raw_name:
            updates.append((zid, candidate))

    for zid, _ in updates:
        conn.execute(
            sa.text("UPDATE delivery_zones SET name = :tmp WHERE id = :id"),
            {"tmp": f"__MIG_ZONE_{zid}__", "id": zid},
        )
    for zid, new_name in updates:
        conn.execute(
            sa.text("UPDATE delivery_zones SET name = :name WHERE id = :id"),
            {"name": new_name, "id": zid},
        )

    op.create_index(
        "uq_delivery_zones_name_lower",
        "delivery_zones",
        [sa.text("lower(name)")],
        unique=True,
    )


def downgrade() -> None:
    """Supprime l'index unique insensible à la casse sur delivery_zones(lower(name))."""
    op.drop_index("uq_delivery_zones_name_lower", table_name="delivery_zones")

