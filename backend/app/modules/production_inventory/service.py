from collections import defaultdict
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AuditLog,
    Ingredient,
    Order,
    OrderStatus,
    Product,
    StockMovement,
    StockMovementType,
)
from app.modules.production_inventory.schemas import StockMovementCreate


def apply_stock_movement(
    db: Session,
    payload: StockMovementCreate,
    staff_user_id: int,
) -> StockMovement:
    # Verrouillage de ligne (with_for_update) pour cohérence multi-utilisateurs (§7.5)
    ingredient = db.scalar(
        select(Ingredient).where(Ingredient.id == payload.ingredient_id).with_for_update()
    )
    if ingredient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ingrédient introuvable")

    if payload.movement_type == StockMovementType.IN:
        ingredient.current_stock += payload.quantity
        if payload.unit_cost is not None:
            ingredient.unit_cost = payload.unit_cost
    elif payload.movement_type in (StockMovementType.OUT, StockMovementType.WASTE):
        if ingredient.current_stock < payload.quantity:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Stock insuffisant pour cette sortie",
            )
        ingredient.current_stock -= payload.quantity
    elif payload.movement_type == StockMovementType.ADJUSTMENT:
        ingredient.current_stock = max(Decimal("0.000"), payload.quantity)

    movement = StockMovement(
        ingredient_id=ingredient.id,
        user_id=staff_user_id,
        movement_type=payload.movement_type,
        quantity=payload.quantity,
        unit_cost=payload.unit_cost,
        reason=payload.reason,
        notes=payload.notes,
    )
    db.add(movement)
    db.flush()
    db.add(
        AuditLog(
            user_id=staff_user_id,
            action="stock_movement",
            entity_type="ingredient",
            entity_id=str(ingredient.id),
            details=f"type={payload.movement_type.value}, qty={payload.quantity}, new_stock={ingredient.current_stock}",
        )
    )
    db.commit()
    db.refresh(movement)
    return movement


def compute_production_ingredient_needs(db: Session) -> list[dict]:
    """Calcule les besoins en ingrédients pour toutes les commandes à produire (§2.2)."""
    active_prod_statuses = [
        OrderStatus.CONFIRMED,
        OrderStatus.PENDING_PRODUCTION,
        OrderStatus.IN_PREPARATION,
    ]
    orders = list(
        db.scalars(select(Order).where(Order.status.in_(active_prod_statuses))).all()
    )

    needed_by_ingredient: dict[int, Decimal] = defaultdict(lambda: Decimal("0.000"))
    ingredients_map: dict[int, Ingredient] = {}

    for order in orders:
        for item in order.items:
            if item.product_id is None:
                continue
            product = db.get(Product, item.product_id)
            if product is None or product.recipe is None or product.recipe.yield_quantity <= 0:
                continue
            factor = Decimal(item.quantity) / Decimal(product.recipe.yield_quantity)
            for recipe_item in product.recipe.items:
                ing = recipe_item.ingredient
                ingredients_map[ing.id] = ing
                needed_by_ingredient[ing.id] += (recipe_item.quantity * factor).quantize(Decimal("0.001"))

    results = []
    for ing_id, required_qty in needed_by_ingredient.items():
        ing = ingredients_map[ing_id]
        shortage = max(Decimal("0.000"), required_qty - ing.current_stock).quantize(Decimal("0.001"))
        results.append(
            {
                "ingredient_id": ing.id,
                "ingredient_name": ing.name,
                "unit": ing.unit,
                "required_quantity": float(required_qty),
                "current_stock": float(ing.current_stock),
                "shortage_quantity": float(shortage),
                "is_shortage": shortage > 0,
            }
        )
    return sorted(results, key=lambda r: (not r["is_shortage"], r["ingredient_name"]))

