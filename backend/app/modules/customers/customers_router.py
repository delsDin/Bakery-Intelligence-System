from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, require_permission
from app.core.database import get_db
from app.models import AuditLog, Customer, CustomerAddress, Order, OrderStatus, User
from app.modules.customers.permissions import CUSTOMERS_READ, CUSTOMERS_WRITE
from app.modules.customers.schemas import (
    CustomerAddressCreate,
    CustomerAddressOut,
    CustomerCreate,
    CustomerDetailOut,
    CustomerOut,
    CustomerSelfOut,
    CustomerSelfUpdate,
    CustomerUpdate,
)
from app.modules.analytics_ml import ml_service
from app.modules.analytics_ml.schemas import ProductRecommendationOut

router = APIRouter(prefix="/api/customers", tags=["Clients"])


@router.get("", response_model=list[CustomerOut])
def list_customers(
    q: str | None = Query(default=None, description="Recherche par nom ou téléphone"),
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CUSTOMERS_READ)),
):
    stmt = select(Customer)
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(
            or_(
                Customer.first_name.ilike(pattern),
                Customer.last_name.ilike(pattern),
                Customer.phone.ilike(pattern),
            )
        )
    stmt = stmt.order_by(Customer.id.desc()).offset(skip).limit(limit)
    return list(db.scalars(stmt).all())


@router.post("", response_model=CustomerOut, status_code=status.HTTP_201_CREATED)
def create_customer(
    payload: CustomerCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(CUSTOMERS_WRITE)),
):
    """Crée une fiche client avec contrôle d'unicité téléphone/e-mail et journalisation AuditLog."""
    existing = db.scalar(select(Customer).where(Customer.phone == payload.phone))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Un client existe déjà avec ce numéro (id={existing.id})",
        )
    if payload.email is not None:
        existing_email = db.scalar(
            select(Customer).where(func.lower(Customer.email) == str(payload.email).lower())
        )
        if existing_email is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cette adresse e-mail est déjà utilisée",
            )
    customer = Customer(**payload.model_dump())
    db.add(customer)
    try:
        db.flush()
        db.add(
            AuditLog(
                user_id=staff.id,
                action="create_customer",
                entity_type="customer",
                entity_id=str(customer.id),
                details=f"phone={customer.phone}",
            )
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflit d'unicité sur la fiche client (téléphone ou e-mail déjà utilisé).",
        ) from exc
    db.refresh(customer)
    return customer


@router.patch("/me", response_model=CustomerSelfOut)
def update_my_profile(
    payload: CustomerSelfUpdate,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Met à jour le profil du client connecté avec contrôle d'unicité e-mail."""
    data = payload.model_dump(exclude_unset=True)
    if "email" in data and data["email"] is not None:
        existing_email = db.scalar(
            select(Customer).where(
                func.lower(Customer.email) == str(data["email"]).lower(),
                Customer.id != customer.id,
            )
        )
        if existing_email is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cette adresse e-mail est déjà utilisée")
    for field, value in data.items():
        setattr(customer, field, value)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cette adresse e-mail est déjà utilisée",
        ) from exc
    db.refresh(customer)
    return customer


@router.get("/me/recommendations", response_model=list[ProductRecommendationOut])
def get_my_recommendations(
    limit: int = Query(default=5, ge=1, le=20),
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Retourne des recommandations personnalisées pour le client connecté."""
    return ml_service.recommend_for_customer(db=db, customer_id=customer.id, limit=limit)


@router.get("/me/addresses", response_model=list[CustomerAddressOut])
def list_my_addresses(
    customer: Customer = Depends(get_current_customer),
):
    return customer.addresses


@router.post("/me/addresses", response_model=CustomerAddressOut, status_code=status.HTTP_201_CREATED)
def add_my_address(
    payload: CustomerAddressCreate,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    address = CustomerAddress(customer_id=customer.id, **payload.model_dump())
    db.add(address)
    db.commit()
    db.refresh(address)
    return address


@router.delete("/me/addresses/{address_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_my_address(
    address_id: int,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    address = db.scalar(
        select(CustomerAddress).where(
            CustomerAddress.id == address_id,
            CustomerAddress.customer_id == customer.id,
        )
    )
    if address is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Adresse introuvable")
    db.delete(address)
    db.commit()


@router.get("/{customer_id}", response_model=CustomerDetailOut)
def get_customer(
    customer_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CUSTOMERS_READ)),
):
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client introuvable")

    valid_statuses = [
        s for s in OrderStatus if s not in (OrderStatus.CANCELLED, OrderStatus.REFUSED)
    ]
    row = db.execute(
        select(
            func.count(Order.id).label("orders_count"),
            func.coalesce(func.sum(Order.total_amount), Decimal("0.00")).label("total_spent"),
            func.max(Order.created_at).label("last_order_at"),
        ).where(Order.customer_id == customer.id, Order.status.in_(valid_statuses))
    ).one()

    base = CustomerOut.model_validate(customer)
    return CustomerDetailOut(
        **base.model_dump(),
        orders_count=int(row.orders_count or 0),
        total_spent=float(row.total_spent or 0),
        last_order_at=row.last_order_at,
    )


@router.patch("/{customer_id}", response_model=CustomerOut)
def update_customer(
    customer_id: int,
    payload: CustomerUpdate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(CUSTOMERS_WRITE)),
):
    """Met à jour une fiche client depuis le back-office avec journalisation AuditLog."""
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client introuvable")
    data = payload.model_dump(exclude_unset=True)
    if "email" in data and data["email"] is not None:
        existing_email = db.scalar(
            select(Customer).where(
                func.lower(Customer.email) == str(data["email"]).lower(),
                Customer.id != customer.id,
            )
        )
        if existing_email is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cette adresse e-mail est déjà utilisée")
    for field, value in data.items():
        setattr(customer, field, value)
    db.add(
        AuditLog(
            user_id=staff.id,
            action="update_customer",
            entity_type="customer",
            entity_id=str(customer.id),
            details=f"fields={sorted(data.keys())}",
        )
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cette adresse e-mail est déjà utilisée",
        ) from exc
    db.refresh(customer)
    return customer
