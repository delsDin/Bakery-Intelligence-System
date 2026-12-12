"""Normalisation des codes promotionnels et unicité du ciblage produit.

Revision ID: d4f6a9b28e13
Revises: c2e4f8a19b37
Create Date: 2026-12-11 11:30:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d4f6a9b28e13"
down_revision: Union[str, Sequence[str], None] = "c2e4f8a19b37"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Nettoie les doublons puis crée les contraintes d'unicité sur promotions et promotion_products."""
    conn = op.get_bind()

    # 1. Déduplique les associations (promotion_id, product_id) existantes avant contrainte unique
    duplicate_pp_rows = conn.execute(
        sa.text(
            "SELECT id, promotion_id, product_id FROM promotion_products ORDER BY id ASC"
        )
    ).fetchall()
    seen_pairs: set[tuple[int, int]] = set()
    pp_ids_to_delete: list[int] = []
    for row_id, promo_id, prod_id in duplicate_pp_rows:
        pair = (int(promo_id), int(prod_id))
        if pair in seen_pairs:
            pp_ids_to_delete.append(int(row_id))
        else:
            seen_pairs.add(pair)
    for row_id in pp_ids_to_delete:
        conn.execute(sa.text("DELETE FROM promotion_products WHERE id = :id"), {"id": row_id})

    with op.batch_alter_table("promotion_products") as batch_op:
        batch_op.create_unique_constraint(
            "uq_promotion_products_pair", ["promotion_id", "product_id"]
        )

    # 2. Normalise les codes existants en majuscules sans espaces et résout les collisions de casse
    promo_rows = conn.execute(
        sa.text("SELECT id, code FROM promotions WHERE code IS NOT NULL ORDER BY id ASC")
    ).fetchall()
    seen_lower_codes: set[str] = set()
    updates: list[tuple[int, str | None]] = []
    for promo_id, raw_code in promo_rows:
        pid = int(promo_id)
        cleaned = str(raw_code).strip().upper()
        if not cleaned:
            updates.append((pid, None))
            continue
        candidate = cleaned
        if candidate.lower() in seen_lower_codes:
            suffix = f"-{pid}"
            candidate = f"{cleaned[: 50 - len(suffix)]}{suffix}"
        seen_lower_codes.add(candidate.lower())
        if candidate != raw_code:
            updates.append((pid, candidate))

    # Passe transitoire pour éviter les collisions temporaires sur la contrainte unique exacte
    for pid, new_code in updates:
        if new_code is not None:
            conn.execute(
                sa.text("UPDATE promotions SET code = :tmp WHERE id = :id"),
                {"tmp": f"__MIG_{pid}__", "id": pid},
            )
    for pid, new_code in updates:
        conn.execute(
            sa.text("UPDATE promotions SET code = :code WHERE id = :id"),
            {"code": new_code, "id": pid},
        )

    op.create_index(
        "uq_promotions_code_lower",
        "promotions",
        [sa.text("lower(code)")],
        unique=True,
        postgresql_where=sa.text("code IS NOT NULL"),
        sqlite_where=sa.text("code IS NOT NULL"),
    )


def downgrade() -> None:
    """Supprime l'index insensible à la casse sur code et la contrainte unique promotion_products."""
    op.drop_index("uq_promotions_code_lower", table_name="promotions")
    with op.batch_alter_table("promotion_products") as batch_op:
        batch_op.drop_constraint("uq_promotion_products_pair", type_="unique")

