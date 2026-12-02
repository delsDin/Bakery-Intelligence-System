from datetime import datetime, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.database import get_db
from app.models import AuditLog, Order, OrderStatus, Promotion, PromotionProduct, User
from app.schemas.operations import PromotionCreate, PromotionOut, PromotionStatsOut, PromotionUpdate

router = APIRouter(prefix="/api/promotions", tags=["Promotions"])


@router.get("", response_model=list[PromotionOut])
def list_promotions(
    active_only: bool = True,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
):
    stmt = select(Promotion)
    if active_only:
        now = datetime.now(timezone.utc)
        stmt = stmt.where(
            Promotion.is_active.is_(True),
            Promotion.start_date <= now,
            Promotion.end_date >= now,
        )
    return list(db.scalars(stmt.order_by(Promotion.id.desc()).offset(skip).limit(limit)).all())


@router.post("", response_model=PromotionOut, status_code=status.HTTP_201_CREATED)
def create_promotion(
    payload: PromotionCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles("admin")),
):
    if payload.code and db.scalar(select(Promotion).where(Promotion.code == payload.code)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce code promo existe déjà")

    data = payload.model_dump(exclude={"product_ids"})
    promo = Promotion(**data)
    for pid in payload.product_ids:
        promo.products.append(PromotionProduct(product_id=pid))
    db.add(promo)
    db.flush()
    db.add(
        AuditLog(
            user_id=admin.id,
            action="create_promotion",
            entity_type="promotion",
            entity_id=str(promo.id),
            details=f"code={promo.code}, value={promo.discount_value}",
        )
    )
    db.commit()
    db.refresh(promo)
    return promo


@router.patch("/{promotion_id}", response_model=PromotionOut)
def update_promotion(
    promotion_id: int,
    payload: PromotionUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles("admin")),
):
    promo = db.get(Promotion, promotion_id)
    if promo is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Promotion introuvable")

    data = payload.model_dump(exclude_unset=True, exclude={"product_ids"})
    for field, value in data.items():
        setattr(promo, field, value)

    if promo.end_date <= promo.start_date:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La date de fin doit être postérieure à la date de début",
        )

    if payload.product_ids is not None:
        promo.products.clear()
        for pid in payload.product_ids:
            promo.products.append(PromotionProduct(product_id=pid))

    db.add(
        AuditLog(
            user_id=admin.id,
            action="update_promotion",
            entity_type="promotion",
            entity_id=str(promo.id),
        )
    )
    db.commit()
    db.refresh(promo)
    return promo


@router.get("/{promotion_id}/stats", response_model=PromotionStatsOut)
def get_promotion_stats(
    promotion_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "commercial", "stocks_finances")),
):
    promo = db.get(Promotion, promotion_id)
    if promo is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Promotion introuvable")

    valid_statuses = [
        s for s in OrderStatus if s not in (OrderStatus.CANCELLED, OrderStatus.REFUSED)
    ]
    orders = list(
        db.scalars(
            select(Order).where(Order.promotion_id == promo.id, Order.status.in_(valid_statuses))
        ).all()
    )

    total_sales = sum((o.total_amount for o in orders), Decimal("0.00"))
    total_discount = sum((o.discount_amount for o in orders), Decimal("0.00"))
    total_production_cost = sum(
        (item.unit_cost_snapshot * Decimal(item.quantity) for o in orders for item in o.items),
        Decimal("0.00"),
    )
    revenue_ex_delivery = sum((o.subtotal_amount - o.discount_amount for o in orders), Decimal("0.00"))
    estimated_margin = revenue_ex_delivery - total_production_cost

    return PromotionStatsOut(
        promotion_id=promo.id,
        name=promo.name,
        code=promo.code,
        orders_count=len(orders),
        total_sales=float(total_sales),
        total_discount_given=float(total_discount),
        estimated_gross_margin=float(estimated_margin),
    )
