from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, require_roles
from app.core.database import get_db
from app.models import Customer, Order, OrderChannel, OrderStatus, User
from app.schemas.order import OrderCreate, OrderOut, OrderStatusUpdate
from app.services import order_service

router = APIRouter(prefix="/api/orders", tags=["Commandes"])


@router.post("/customer", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
def create_customer_order(
    payload: OrderCreate,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    payload.channel = OrderChannel.WEB
    return order_service.create_order(db, payload, customer_id=customer.id, created_by_user_id=None)


@router.get("/customer/mine", response_model=list[OrderOut])
def list_my_orders(
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    stmt = (
        select(Order)
        .where(Order.customer_id == customer.id)
        .order_by(Order.id.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


@router.get("/customer/mine/{order_id}", response_model=OrderOut)
def get_my_order_detail(
    order_id: int,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    order = db.scalar(
        select(Order).where(Order.id == order_id, Order.customer_id == customer.id)
    )
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande introuvable")
    return order


@router.post("", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
def create_staff_order(
    payload: OrderCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles("admin", "commercial")),
):
    if payload.customer_id is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="customer_id est requis")
    return order_service.create_order(
        db, payload, customer_id=payload.customer_id, created_by_user_id=staff.id
    )


@router.get("", response_model=list[OrderOut])
def list_orders(
    status_filter: OrderStatus | None = Query(default=None, alias="status"),
    channel: OrderChannel | None = None,
    customer_id: int | None = None,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "commercial", "production", "stocks_finances")),
):
    stmt = select(Order)
    if status_filter is not None:
        stmt = stmt.where(Order.status == status_filter)
    if channel is not None:
        stmt = stmt.where(Order.channel == channel)
    if customer_id is not None:
        stmt = stmt.where(Order.customer_id == customer_id)
    stmt = stmt.order_by(Order.id.desc()).offset(skip).limit(limit)
    return list(db.scalars(stmt).all())


@router.get("/{order_id}", response_model=OrderOut)
def get_order(
    order_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "commercial", "production", "stocks_finances")),
):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande introuvable")
    return order


@router.patch("/{order_id}/status", response_model=OrderOut)
def update_order_status(
    order_id: int,
    payload: OrderStatusUpdate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles("admin", "commercial", "production")),
):
    return order_service.transition_order_status(
        db,
        order_id,
        payload.status,
        staff.id,
        auto_deduct_stock=payload.auto_deduct_stock,
    )
