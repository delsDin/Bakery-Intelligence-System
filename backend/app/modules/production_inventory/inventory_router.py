from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.database import get_db
from app.core.modules import require_module
from app.models import Ingredient, StockMovement, User
from app.modules.production_inventory.schemas import IngredientOut, StockMovementCreate, StockMovementOut
from app.modules.production_inventory import service as inventory_service

router = APIRouter(prefix="/api/inventory", tags=["Stocks"], dependencies=[Depends(require_module("production_inventory"))])


@router.get("/alerts", response_model=list[IngredientOut])
def list_stock_alerts(
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "production", "stocks_finances")),
):
    stmt = (
        select(Ingredient)
        .where(Ingredient.current_stock <= Ingredient.min_stock_alert)
        .order_by(Ingredient.current_stock.asc())
    )
    return list(db.scalars(stmt).all())


@router.get("/movements", response_model=list[StockMovementOut])
def list_movements(
    ingredient_id: int | None = None,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "production", "stocks_finances")),
):
    stmt = select(StockMovement)
    if ingredient_id is not None:
        stmt = stmt.where(StockMovement.ingredient_id == ingredient_id)
    return list(db.scalars(stmt.order_by(StockMovement.id.desc()).offset(skip).limit(limit)).all())


@router.post("/movements", response_model=StockMovementOut, status_code=status.HTTP_201_CREATED)
def create_stock_movement(
    payload: StockMovementCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles("admin", "stocks_finances", "production")),
):
    return inventory_service.apply_stock_movement(db, payload, staff.id)
