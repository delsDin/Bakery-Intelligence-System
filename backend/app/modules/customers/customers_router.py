"""Routeur REST de gestion des fiches clients, de leur profil et de leur carnet d'adresses.

Expose la recherche paginée et le CRUD back-office des clients (avec AuditLog),
la mise à jour autonome du profil client sans exposition des notes internes,
les recommandations personnalisées et le CRUD complet du carnet d'adresses
(client et personnel) avec garantie d'adresse par défaut unique.
"""

from decimal import Decimal
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, require_permission
from app.core.database import get_db
from app.core.modules import require_module
from app.models import (
    AssistantConversationMessage,
    AssistantHumanHandoff,
    AssistantSession,
    AuditLog,
    Customer,
    CustomerAddress,
    CustomerFavorite,
    CustomerSegment,
    Delivery,
    Notification,
    Order,
    OrderStatus,
    ProductReview,
    User,
    UserBehaviorEvent,
    WhatsAppInboundMessage,
)
from app.modules.analytics_ml.schemas import ProductRecommendationOut
from app.modules.customers.permissions import CUSTOMERS_READ, CUSTOMERS_WRITE
from app.modules.customers.schemas import (
    CustomerAddressCreate,
    CustomerAddressOut,
    CustomerAddressUpdate,
    CustomerCreate,
    CustomerDetailOut,
    CustomerOut,
    CustomerSelfOut,
    CustomerSelfUpdate,
    CustomerUpdate,
)

router = APIRouter(prefix="/api/customers", tags=["Clients"])

MAX_CUSTOMER_ADDRESSES = 20


class CustomerAnonymizeOut(BaseModel):
    """Résumé de l'anonymisation RGPD d'une fiche client."""

    customer_id: int
    anonymized: bool = True
    addresses_deleted: int = 0
    notifications_deleted: int = 0


def _anonymize_customer(
    db: Session,
    customer: Customer,
    *,
    actor_user_id: int | None = None,
) -> CustomerAnonymizeOut:
    """Anonymise définitivement les données personnelles d'un client tout en préservant l'intégrité comptable."""
    customer_id = customer.id
    addresses_deleted = int(
        db.execute(delete(CustomerAddress).where(CustomerAddress.customer_id == customer_id)).rowcount or 0  # type: ignore[attr-defined]
    )
    notifications_deleted = int(
        db.execute(delete(Notification).where(Notification.customer_id == customer_id)).rowcount or 0  # type: ignore[attr-defined]
    )
    # Nettoyage des traces comportementales et conversationnelles liées à ce client
    db.execute(
        update(UserBehaviorEvent)
        .where(UserBehaviorEvent.customer_id == customer_id)
        .values(customer_id=None)
    )
    db.execute(delete(CustomerFavorite).where(CustomerFavorite.customer_id == customer_id))
    db.execute(delete(CustomerSegment).where(CustomerSegment.customer_id == customer_id))
    db.execute(delete(AssistantConversationMessage).where(AssistantConversationMessage.customer_id == customer_id))
    db.execute(delete(AssistantSession).where(AssistantSession.customer_id == customer_id))
    db.execute(delete(AssistantHumanHandoff).where(AssistantHumanHandoff.customer_id == customer_id))
    db.execute(delete(WhatsAppInboundMessage).where(WhatsAppInboundMessage.customer_id == customer_id))

    # Anonymisation des données personnelles sur les livraisons et avis associés aux commandes du client
    customer_order_ids = select(Order.id).where(Order.customer_id == customer_id)
    db.execute(
        update(Delivery)
        .where(Delivery.order_id.in_(customer_order_ids))
        .values(
            recipient_name="Client Anonymisé",
            recipient_phone=f"anon:{customer_id}",
            address="Adresse anonymisée",
            instructions=None,
            destination_latitude=None,
            destination_longitude=None,
        )
    )
    db.execute(
        update(ProductReview)
        .where(ProductReview.customer_id == customer_id)
        .values(comment=None)
    )

    customer.first_name = "Client"
    customer.last_name = f"Anonymisé #{customer_id}"
    customer.phone = f"anon:{customer_id}"
    customer.email = None
    customer.password_hash = None
    customer.preferences = None
    customer.notes = None
    customer.preferred_channel = None
    customer.marketing_opt_in = False
    customer.whatsapp_opt_in = False
    customer.phone_verified_at = None
    customer.is_active = False
    customer.token_version += 1

    db.add(
        AuditLog(
            user_id=actor_user_id,
            action="anonymize_customer",
            entity_type="customer",
            entity_id=str(customer_id),
            details=f"addresses_deleted={addresses_deleted}, notifications_deleted={notifications_deleted}",
        )
    )
    db.commit()
    return CustomerAnonymizeOut(
        customer_id=customer_id,
        anonymized=True,
        addresses_deleted=addresses_deleted,
        notifications_deleted=notifications_deleted,
    )


def _escape_like(term: str) -> str:
    """Échappe les jokers SQL LIKE (\\, %, _) pour une recherche littérale."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _merge_client_preferences(existing_raw: str | None, new_value: str | None) -> str | None:
    """Préserve la mémoire structurée de l'assistant (allergies, etc.) si elle existe déjà en JSON."""
    raw = (existing_raw or "").strip()
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and any(
                k in parsed for k in ("allergy", "favorite_product", "important_date", "tone", "note")
            ):
                if new_value:
                    notes = [str(x).strip() for x in parsed.get("note", []) if str(x).strip()] if isinstance(parsed.get("note"), list) else []
                    if not any(item.lower() == new_value.lower() for item in notes):
                        notes.append(new_value[:180])
                    parsed["note"] = notes[-8:]
                return json.dumps(parsed, ensure_ascii=False)
        except Exception:
            pass
    return new_value


def _clear_default_addresses(db: Session, customer_id: int, *, exclude_id: int | None = None) -> None:
    """Désactive l'indicateur is_default sur les autres adresses d'un client avant d'en définir une nouvelle."""
    stmt = select(CustomerAddress).where(
        CustomerAddress.customer_id == customer_id,
        CustomerAddress.is_default.is_(True),
    )
    if exclude_id is not None:
        stmt = stmt.where(CustomerAddress.id != exclude_id)
    for addr in db.scalars(stmt).all():
        addr.is_default = False
    db.flush()


def _create_address_for_customer(
    db: Session,
    customer_id: int,
    payload: CustomerAddressCreate,
    *,
    staff_user_id: int | None = None,
) -> CustomerAddress:
    """Ajoute une adresse au carnet d'un client sous verrou ligne (limite max et unicité du défaut)."""
    db.scalar(select(Customer.id).where(Customer.id == customer_id).with_for_update())
    count = int(
        db.scalar(select(func.count(CustomerAddress.id)).where(CustomerAddress.customer_id == customer_id)) or 0
    )
    if count >= MAX_CUSTOMER_ADDRESSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Nombre maximal d'adresses atteint ({MAX_CUSTOMER_ADDRESSES}).",
        )
    if payload.is_default:
        _clear_default_addresses(db, customer_id)
    address = CustomerAddress(customer_id=customer_id, **payload.model_dump())
    db.add(address)
    try:
        db.flush()
        if staff_user_id is not None:
            db.add(
                AuditLog(
                    user_id=staff_user_id,
                    action="create_customer_address",
                    entity_type="customer_address",
                    entity_id=str(address.id),
                    details=f"customer_id={customer_id}, label={address.label}",
                )
            )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflit concurrent sur l'adresse par défaut du client. Veuillez réessayer.",
        ) from exc
    db.refresh(address)
    return address


def _update_address_for_customer(
    db: Session,
    customer_id: int,
    address_id: int,
    payload: CustomerAddressUpdate,
    *,
    staff_user_id: int | None = None,
) -> CustomerAddress:
    """Met à jour partiellement une adresse client sous verrou ligne (au plus une adresse par défaut)."""
    db.scalar(select(Customer.id).where(Customer.id == customer_id).with_for_update())
    address = db.scalar(
        select(CustomerAddress).where(
            CustomerAddress.id == address_id,
            CustomerAddress.customer_id == customer_id,
        )
    )
    if address is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Adresse introuvable")
    data = payload.model_dump(exclude_unset=True)
    if data.get("is_default") is True:
        _clear_default_addresses(db, customer_id, exclude_id=address_id)
    for field, value in data.items():
        setattr(address, field, value)
    if staff_user_id is not None:
        db.add(
            AuditLog(
                user_id=staff_user_id,
                action="update_customer_address",
                entity_type="customer_address",
                entity_id=str(address.id),
                details=f"customer_id={customer_id}, fields={sorted(data.keys())}",
            )
        )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflit concurrent sur l'adresse par défaut du client. Veuillez réessayer.",
        ) from exc
    db.refresh(address)
    return address


def _delete_address_for_customer(
    db: Session,
    customer_id: int,
    address_id: int,
    *,
    staff_user_id: int | None = None,
) -> None:
    """Supprime une adresse appartenant au client ciblé."""
    address = db.scalar(
        select(CustomerAddress).where(
            CustomerAddress.id == address_id,
            CustomerAddress.customer_id == customer_id,
        )
    )
    if address is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Adresse introuvable")
    if staff_user_id is not None:
        db.add(
            AuditLog(
                user_id=staff_user_id,
                action="delete_customer_address",
                entity_type="customer_address",
                entity_id=str(address.id),
                details=f"customer_id={customer_id}",
            )
        )
    db.delete(address)
    db.commit()


@router.get("", response_model=list[CustomerOut])
def list_customers(
    response: Response,
    q: str | None = Query(default=None, description="Recherche par nom ou téléphone"),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CUSTOMERS_READ)),
):
    """Liste paginée et filtrable des clients pour le back-office (jokers LIKE échappés, en-tête X-Total-Count)."""
    base_stmt = select(Customer)
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip())}%"
        base_stmt = base_stmt.where(
            or_(
                Customer.first_name.ilike(pattern, escape="\\"),
                Customer.last_name.ilike(pattern, escape="\\"),
                Customer.phone.ilike(pattern, escape="\\"),
            )
        )
    total = int(db.scalar(select(func.count()).select_from(base_stmt.subquery())) or 0)
    response.headers["X-Total-Count"] = str(total)
    stmt = base_stmt.order_by(Customer.id.desc()).offset(skip).limit(limit)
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
    raw_data = payload.model_dump()
    if raw_data.get("preferred_channel") is not None:
        raw_data["preferred_channel"] = raw_data["preferred_channel"].value
    customer = Customer(**raw_data)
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
    if "preferred_channel" in data and data["preferred_channel"] is not None:
        data["preferred_channel"] = data["preferred_channel"].value
    if "email" in data and data["email"] is not None:
        existing_email = db.scalar(
            select(Customer).where(
                func.lower(Customer.email) == str(data["email"]).lower(),
                Customer.id != customer.id,
            )
        )
        if existing_email is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cette adresse e-mail est déjà utilisée")
    if "preferences" in data:
        data["preferences"] = _merge_client_preferences(customer.preferences, data["preferences"])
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


@router.delete("/me", response_model=CustomerAnonymizeOut)
def anonymize_my_account(
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Droit à l'oubli RGPD : anonymise le compte du client connecté et révoque toutes ses sessions."""
    return _anonymize_customer(db, customer, actor_user_id=None)


@router.get(
    "/me/recommendations",
    response_model=list[ProductRecommendationOut],
    dependencies=[Depends(require_module("analytics_ml"))],
)
def get_my_recommendations(
    limit: int = Query(default=5, ge=1, le=20),
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Retourne des recommandations personnalisées pour le client connecté (requiert le module analytics_ml)."""
    from app.modules.analytics_ml import ml_service

    return ml_service.recommend_for_customer(db=db, customer_id=customer.id, limit=limit)


@router.get("/me/addresses", response_model=list[CustomerAddressOut])
def list_my_addresses(
    customer: Customer = Depends(get_current_customer),
):
    """Liste les adresses enregistrées dans le carnet du client connecté."""
    return customer.addresses


@router.post("/me/addresses", response_model=CustomerAddressOut, status_code=status.HTTP_201_CREATED)
def add_my_address(
    payload: CustomerAddressCreate,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Ajoute une adresse au carnet du client connecté (bascule automatique si is_default=True)."""
    return _create_address_for_customer(db, customer.id, payload)


@router.patch("/me/addresses/{address_id}", response_model=CustomerAddressOut)
def update_my_address(
    address_id: int,
    payload: CustomerAddressUpdate,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Met à jour une adresse appartenant au client connecté."""
    return _update_address_for_customer(db, customer.id, address_id, payload)


@router.delete("/me/addresses/{address_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_my_address(
    address_id: int,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Supprime une adresse appartenant au client connecté."""
    _delete_address_for_customer(db, customer.id, address_id)


@router.get("/{customer_id}", response_model=CustomerDetailOut)
def get_customer(
    customer_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CUSTOMERS_READ)),
):
    """Retourne la fiche complète d'un client avec ses indicateurs d'achat en précision Decimal."""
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
        total_spent=Decimal(row.total_spent or Decimal("0.00")),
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
    if "preferred_channel" in data and data["preferred_channel"] is not None:
        data["preferred_channel"] = data["preferred_channel"].value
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


@router.get("/{customer_id}/addresses", response_model=list[CustomerAddressOut])
def staff_list_customer_addresses(
    customer_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CUSTOMERS_READ)),
):
    """Liste les adresses enregistrées pour un client (accès back-office)."""
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client introuvable")
    return customer.addresses


@router.post("/{customer_id}/addresses", response_model=CustomerAddressOut, status_code=status.HTTP_201_CREATED)
def staff_add_customer_address(
    customer_id: int,
    payload: CustomerAddressCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(CUSTOMERS_WRITE)),
):
    """Ajoute une adresse au carnet d'un client depuis le back-office avec AuditLog."""
    if db.get(Customer, customer_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client introuvable")
    return _create_address_for_customer(db, customer_id, payload, staff_user_id=staff.id)


@router.patch("/{customer_id}/addresses/{address_id}", response_model=CustomerAddressOut)
def staff_update_customer_address(
    customer_id: int,
    address_id: int,
    payload: CustomerAddressUpdate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(CUSTOMERS_WRITE)),
):
    """Met à jour une adresse client depuis le back-office avec AuditLog."""
    if db.get(Customer, customer_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client introuvable")
    return _update_address_for_customer(db, customer_id, address_id, payload, staff_user_id=staff.id)


@router.delete("/{customer_id}/anonymize", response_model=CustomerAnonymizeOut)
def staff_anonymize_customer(
    customer_id: int,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(CUSTOMERS_WRITE)),
):
    """Anonymise définitivement une fiche client depuis le back-office (droit à l'oubli RGPD + AuditLog)."""
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client introuvable")
    return _anonymize_customer(db, customer, actor_user_id=staff.id)


@router.delete("/{customer_id}/addresses/{address_id}", status_code=status.HTTP_204_NO_CONTENT)
def staff_delete_customer_address(
    customer_id: int,
    address_id: int,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(CUSTOMERS_WRITE)),
):
    """Supprime une adresse client depuis le back-office avec AuditLog."""
    if db.get(Customer, customer_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client introuvable")
    _delete_address_for_customer(db, customer_id, address_id, staff_user_id=staff.id)
