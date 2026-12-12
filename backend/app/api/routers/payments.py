from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, require_roles
from app.core.database import get_db
from app.models import Customer, Order, Payment, User
from app.schemas.order import PaymentCreate, PaymentOut, PaymentUpdate
from app.services import payment_service

router = APIRouter(prefix="/api/payments", tags=["Paiements"])


@router.post("", response_model=PaymentOut, status_code=status.HTTP_201_CREATED)
def record_payment(
    payload: PaymentCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles("admin", "commercial", "stocks_finances")),
):
    return payment_service.record_payment(db, payload, staff.id)


@router.patch("/{payment_id}", response_model=PaymentOut)
def update_payment_status(
    payment_id: int,
    payload: PaymentUpdate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles("admin", "commercial", "stocks_finances")),
):
    return payment_service.update_payment_status(
        db, payment_id, payload.status, payload.external_reference, staff.id
    )


@router.get("/customer/mine", response_model=list[PaymentOut])
def list_my_payments(
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    stmt = (
        select(Payment)
        .join(Order, Order.id == Payment.order_id)
        .where(Order.customer_id == customer.id)
        .order_by(Payment.id.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


@router.get("", response_model=list[PaymentOut])
def list_payments(
    order_id: int | None = None,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "commercial", "stocks_finances")),
):
    stmt = select(Payment)
    if order_id is not None:
        stmt = stmt.where(Payment.order_id == order_id)
    return list(db.scalars(stmt.order_by(Payment.id.desc()).offset(skip).limit(limit)).all())
