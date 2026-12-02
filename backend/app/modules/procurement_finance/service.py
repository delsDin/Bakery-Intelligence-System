"""Service métier d'approvisionnement (fournisseurs, achats et calcul du CUMP).

Lors de l'enregistrement d'un achat d'ingrédients, ce module met à jour de façon
atomique le stock disponible, recalcule le coût unitaire moyen pondéré (CUMP),
crée les mouvements de stock correspondants et enregistre la dépense associée.
"""

from datetime import date, datetime, timezone
from decimal import Decimal
import secrets

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AuditLog,
    Expense,
    Ingredient,
    Purchase,
    PurchaseItem,
    StockMovement,
    StockMovementType,
    Supplier,
)


def _generate_purchase_ref() -> str:
    """Génère une référence unique horodatée pour un achat fournisseur."""
    now = datetime.now(timezone.utc)
    return f"ACH-{now.strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"


def record_purchase(
    db: Session,
    supplier_id: int,
    purchase_date: date,
    items_data: list[dict],
    notes: str | None,
    staff_user_id: int,
) -> Purchase:
    """Enregistre un achat, met à jour les stocks/CUMP et génère la dépense liée."""
    supplier = db.get(Supplier, supplier_id)
    if supplier is None or not supplier.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fournisseur introuvable ou inactif")

    purchase_items: list[PurchaseItem] = []
    total_amount = Decimal("0.00")
    ref = _generate_purchase_ref()

    for item in items_data:
        ingredient = db.scalar(
            select(Ingredient).where(Ingredient.id == item["ingredient_id"]).with_for_update()
        )
        if ingredient is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Ingrédient {item['ingredient_id']} introuvable",
            )

        qty: Decimal = item["quantity"]
        unit_cost: Decimal = item["unit_cost"]
        line_total = (qty * unit_cost).quantize(Decimal("0.01"))
        total_amount += line_total

        # Calcul du coût unitaire moyen pondéré (CUMP)
        old_stock = ingredient.current_stock
        new_stock = old_stock + qty
        if new_stock > Decimal("0.000"):
            weighted_cost = ((old_stock * ingredient.unit_cost) + (qty * unit_cost)) / new_stock
            ingredient.unit_cost = weighted_cost.quantize(Decimal("0.0001"))
        ingredient.current_stock = new_stock

        purchase_items.append(
            PurchaseItem(
                ingredient_id=ingredient.id,
                quantity=qty,
                unit_cost=unit_cost,
                line_total=line_total,
            )
        )
        db.add(
            StockMovement(
                ingredient_id=ingredient.id,
                user_id=staff_user_id,
                movement_type=StockMovementType.IN,
                quantity=qty,
                unit_cost=unit_cost,
                reason=f"Achat fournisseur {ref} ({supplier.name})",
            )
        )

    expense = Expense(
        category="matieres_premieres",
        description=f"Achat {ref} chez {supplier.name}",
        amount=total_amount,
        expense_date=purchase_date,
        recorded_by_user_id=staff_user_id,
        notes=notes,
    )
    db.add(expense)
    db.flush()

    purchase = Purchase(
        reference=ref,
        supplier_id=supplier.id,
        recorded_by_user_id=staff_user_id,
        expense_id=expense.id,
        purchase_date=purchase_date,
        total_amount=total_amount,
        notes=notes,
        items=purchase_items,
    )
    db.add(purchase)
    db.flush()

    db.add(
        AuditLog(
            user_id=staff_user_id,
            action="record_purchase",
            entity_type="purchase",
            entity_id=str(purchase.id),
            details=f"supplier={supplier.name}, total={total_amount}",
        )
    )
    db.commit()
    db.refresh(purchase)
    return purchase

