import hmac

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, require_permission
from app.core.database import get_db
from app.core.modules import require_guest_checkout
from app.core.rate_limit import guest_order_rate_limiter
from app.models import Customer, Order, OrderChannel, OrderStatus, User
from app.modules.orders.permissions import ORDERS_CREATE, ORDERS_READ, ORDERS_STATUS_UPDATE
from app.modules.orders.schemas import GuestOrderCreate, GuestOrderOut, OrderCreate, OrderOut, OrderStatusUpdate
from app.modules.orders import service as order_service

router = APIRouter(prefix="/api/orders", tags=["Commandes"])


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@router.post("/guest", response_model=GuestOrderOut, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_guest_checkout)])
def create_guest_order(
    payload: GuestOrderCreate,
    request: Request,
    db: Session = Depends(get_db),
):
    """Permet à un visiteur de commander sans compte avec coupon ou lien de promotion."""
    key = f"guest_order:{_client_ip(request)}"
    guest_order_rate_limiter.check(key, detail="Trop de commandes invité soumises. Veuillez patienter.")
    guest_order_rate_limiter.record_failure(key)
    return order_service.create_guest_order(db=db, payload=payload)


@router.get("/guest/{reference}", response_model=GuestOrderOut, dependencies=[Depends(require_guest_checkout)])
def get_guest_order_by_reference(
    reference: str,
    request: Request,
    token: str = Query(..., min_length=10, description="Jeton de suivi remis lors de la commande invité"),
    db: Session = Depends(get_db),
):
    """Consulte le suivi d'une commande invité grâce à sa référence et son jeton sécurisé."""
    key = f"guest_lookup:{_client_ip(request)}"
    guest_order_rate_limiter.check(key, detail="Trop de tentatives de consultation. Veuillez patienter.")
    order = db.scalar(select(Order).where(Order.reference == reference.strip()))
    if (
        order is None
        or not order.guest_access_token
        or not hmac.compare_digest(token.strip(), order.guest_access_token)
    ):
        guest_order_rate_limiter.record_failure(key)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande invité introuvable ou jeton invalide")
    return order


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
    staff: User = Depends(require_permission(ORDERS_CREATE)),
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
    _: User = Depends(require_permission(ORDERS_READ)),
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
    _: User = Depends(require_permission(ORDERS_READ)),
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
    staff: User = Depends(require_permission(ORDERS_STATUS_UPDATE)),
):
    return order_service.transition_order_status(
        db,
        order_id,
        payload.status,
        staff.id,
        auto_deduct_stock=payload.auto_deduct_stock,
        restock_on_cancel=payload.restock_on_cancel,
    )
