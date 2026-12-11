"""Endpoints REST du module commandes multicanales et commandes invité."""

from datetime import datetime
from decimal import Decimal
import hmac

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, require_permission
from app.core.database import get_db
from app.core.modules import require_guest_checkout
from app.core.rate_limit import get_client_ip, guest_order_rate_limiter
from app.models import Customer, Order, OrderChannel, OrderStatus, ReceptionMode, User
from app.modules.orders.permissions import ORDERS_CREATE, ORDERS_READ, ORDERS_STATUS_UPDATE
from app.modules.orders.schemas import (
    GuestOrderCreate,
    GuestOrderOut,
    GuestOrderReadOut,
    OrderCreate,
    OrderCustomerOut,
    OrderOut,
    OrderQuoteUpdate,
    OrderStatusUpdate,
)
from app.modules.orders import service as order_service

router = APIRouter(prefix="/api/orders", tags=["Commandes"])

_PIN_AUTHORIZED_ROLES: frozenset[str] = frozenset({"admin", "commercial"})


def _escape_like(term: str) -> str:
    """Échappe les jokers SQL LIKE afin d'éviter les recherches non désirées."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _serialize_staff_order(order: Order, staff: User) -> OrderOut:
    """Sérialise une commande pour le personnel en masquant le code PIN hors rôles autorisés."""
    serialized = OrderOut.model_validate(order)
    if serialized.delivery is not None and not (staff.role_codes & _PIN_AUTHORIZED_ROLES):
        serialized.delivery.delivery_pin = None
    return serialized


@router.post("/guest", response_model=GuestOrderOut, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_guest_checkout)])
def create_guest_order(
    payload: GuestOrderCreate,
    request: Request,
    db: Session = Depends(get_db),
):
    """Permet à un visiteur de commander sans compte avec coupon ou lien de promotion."""
    key = f"guest_order:{get_client_ip(request)}"
    guest_order_rate_limiter.check(key, detail="Trop de commandes invité soumises. Veuillez patienter.")
    guest_order_rate_limiter.record_failure(key)
    return order_service.create_guest_order(db=db, payload=payload)


@router.get("/guest/{reference}", response_model=GuestOrderReadOut, dependencies=[Depends(require_guest_checkout)])
def get_guest_order_by_reference(
    reference: str,
    request: Request,
    token: str = Query(..., min_length=10, description="Jeton de suivi remis lors de la commande invité"),
    db: Session = Depends(get_db),
):
    """Consulte le suivi d'une commande invité grâce à sa référence et son jeton sécurisé."""
    key = f"guest_lookup:{get_client_ip(request)}"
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


@router.post("/customer", response_model=OrderCustomerOut, status_code=status.HTTP_201_CREATED)
def create_customer_order(
    payload: OrderCreate,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Crée une commande web pour le client authentifié."""
    payload.channel = OrderChannel.WEB
    return order_service.create_order(
        db,
        payload,
        customer_id=customer.id,
        created_by_user_id=None,
        require_delivery_zone_if_configured=True,
    )


@router.get("/customer/mine", response_model=list[OrderCustomerOut])
def list_my_orders(
    response: Response,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Liste les commandes du client authentifié du plus récent au plus ancien."""
    base_stmt = select(Order).where(Order.customer_id == customer.id)
    total = db.scalar(select(func.count()).select_from(base_stmt.subquery())) or 0
    response.headers["X-Total-Count"] = str(total)
    stmt = base_stmt.order_by(Order.id.desc()).offset(skip).limit(limit)
    return list(db.scalars(stmt).all())


@router.get("/customer/mine/{order_id}", response_model=OrderCustomerOut)
def get_my_order_detail(
    order_id: int,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Retourne le détail d'une commande appartenant au client authentifié."""
    order = db.scalar(
        select(Order).where(Order.id == order_id, Order.customer_id == customer.id)
    )
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande introuvable")
    return order


@router.post("/customer/mine/{order_id}/cancel", response_model=OrderCustomerOut)
def cancel_my_order(
    order_id: int,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Permet au client authentifié d'annuler sa commande tant qu'elle est nouvelle ou confirmée."""
    return order_service.cancel_customer_order(db=db, order_id=order_id, customer_id=customer.id)


@router.post("", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
def create_staff_order(
    payload: OrderCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(ORDERS_CREATE)),
):
    """Enregistre une commande multicanale côté personnel."""
    if payload.customer_id is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="customer_id est requis")
    order = order_service.create_order(
        db, payload, customer_id=payload.customer_id, created_by_user_id=staff.id
    )
    return _serialize_staff_order(order, staff)


@router.get("", response_model=list[OrderOut])
def list_orders(
    response: Response,
    status_filter: OrderStatus | None = Query(default=None, alias="status"),
    channel: OrderChannel | None = None,
    customer_id: int | None = None,
    reception_mode: ReceptionMode | None = None,
    unpaid_only: bool = False,
    q: str | None = Query(default=None, max_length=100),
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(ORDERS_READ)),
):
    """Liste les commandes pour le personnel avec filtres combinables et en-tête X-Total-Count."""
    stmt = select(Order)
    if status_filter is not None:
        stmt = stmt.where(Order.status == status_filter)
    if channel is not None:
        stmt = stmt.where(Order.channel == channel)
    if customer_id is not None:
        stmt = stmt.where(Order.customer_id == customer_id)
    if reception_mode is not None:
        stmt = stmt.where(Order.reception_mode == reception_mode)
    if unpaid_only:
        stmt = stmt.where(Order.balance_due > Decimal("0.00"))
    if date_from is not None:
        stmt = stmt.where(Order.created_at >= date_from)
    if date_to is not None:
        stmt = stmt.where(Order.created_at <= date_to)
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip().lower())}%"
        stmt = stmt.join(Customer, Customer.id == Order.customer_id).where(
            or_(
                func.lower(Order.reference).like(pattern, escape="\\"),
                func.lower(Customer.first_name).like(pattern, escape="\\"),
                func.lower(Customer.last_name).like(pattern, escape="\\"),
                func.lower(Customer.phone).like(pattern, escape="\\"),
            )
        )
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    response.headers["X-Total-Count"] = str(total)
    orders = list(db.scalars(stmt.order_by(Order.id.desc()).offset(skip).limit(limit)).all())
    return [_serialize_staff_order(order, staff) for order in orders]


@router.get("/{order_id}", response_model=OrderOut)
def get_order(
    order_id: int,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(ORDERS_READ)),
):
    """Retourne le détail d'une commande pour le personnel autorisé."""
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande introuvable")
    return _serialize_staff_order(order, staff)


@router.patch("/{order_id}/quote", response_model=OrderOut)
def quote_order(
    order_id: int,
    payload: OrderQuoteUpdate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(ORDERS_CREATE)),
):
    """Fixe le prix des articles sur mesure d'une commande et recalcule le solde dû."""
    order = order_service.quote_custom_order_items(
        db=db,
        order_id=order_id,
        payload=payload,
        staff_user_id=staff.id,
    )
    return _serialize_staff_order(order, staff)


@router.patch("/{order_id}/status", response_model=OrderOut)
def update_order_status(
    order_id: int,
    payload: OrderStatusUpdate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(ORDERS_STATUS_UPDATE)),
):
    """Fait évoluer le statut d'une commande selon la machine à états."""
    order = order_service.transition_order_status(
        db,
        order_id,
        payload.status,
        staff.id,
        auto_deduct_stock=payload.auto_deduct_stock,
        restock_on_cancel=payload.restock_on_cancel,
        staff_role_codes=staff.role_codes,
    )
    return _serialize_staff_order(order, staff)
