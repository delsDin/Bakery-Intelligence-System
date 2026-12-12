from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.database import get_db
from app.models import Delivery, DeliveryStatus, User
from app.schemas.order import DeliveryOut, DeliveryUpdate

router = APIRouter(prefix="/api/deliveries", tags=["Livraisons"])


@router.get("", response_model=list[DeliveryOut])
def list_deliveries(
    status_filter: DeliveryStatus | None = None,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "commercial", "production")),
):
    stmt = select(Delivery)
    if status_filter is not None:
        stmt = stmt.where(Delivery.status == status_filter)
    return list(db.scalars(stmt.order_by(Delivery.id.desc()).offset(skip).limit(limit)).all())


@router.patch("/{delivery_id}", response_model=DeliveryOut)
def update_delivery(
    delivery_id: int,
    payload: DeliveryUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "commercial")),
):
    delivery = db.get(Delivery, delivery_id)
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(delivery, field, value)
    db.commit()
    db.refresh(delivery)
    return delivery
