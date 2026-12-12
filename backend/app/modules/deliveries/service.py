"""Logique métier des livraisons, zones tarifaires, livreurs, PIN et hub WebSocket GPS."""

from collections import defaultdict
from datetime import datetime, timezone
import hmac
import secrets
from typing import Any

import jwt
from fastapi import HTTPException, WebSocket, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.rate_limit import login_rate_limiter
from app.core.security import decode_access_token
from app.models import (
    AuditLog,
    Courier,
    Customer,
    Delivery,
    DeliveryStatus,
    DeliveryZone,
    Order,
    OrderStatus,
    User,
)
from app.modules.deliveries.schemas import (
    CourierCreate,
    CourierUpdate,
    DeliveryConfirmRequest,
    DeliveryFailRequest,
    DeliveryOut,
    DeliveryUpdate,
    DeliveryZoneCreate,
    DeliveryZoneUpdate,
    LocationUpdateRequest,
)
from app.modules.orders import service as order_service

DEFAULT_MAX_WS_PER_ORDER = 20
DEFAULT_MAX_WS_TOTAL = 500
STAFF_PIN_VISIBLE_ROLES: frozenset[str] = frozenset({"admin", "commercial"})
STAFF_TRACKING_ALL_ROLES: frozenset[str] = frozenset({"admin", "commercial", "production"})
COURIER_LINKABLE_ROLES: frozenset[str] = frozenset({"livreur", "admin"})

ALLOWED_DELIVERY_TRANSITIONS: dict[DeliveryStatus, frozenset[DeliveryStatus]] = {
    DeliveryStatus.PENDING: frozenset({DeliveryStatus.ASSIGNED, DeliveryStatus.IN_TRANSIT, DeliveryStatus.FAILED}),
    DeliveryStatus.ASSIGNED: frozenset({DeliveryStatus.PENDING, DeliveryStatus.IN_TRANSIT, DeliveryStatus.FAILED}),
    DeliveryStatus.IN_TRANSIT: frozenset({DeliveryStatus.DELIVERED, DeliveryStatus.FAILED}),
    DeliveryStatus.FAILED: frozenset({DeliveryStatus.PENDING, DeliveryStatus.ASSIGNED}),
    DeliveryStatus.DELIVERED: frozenset(),
}


def _escape_like(term: str) -> str:
    """Échappe les jokers SQL LIKE pour une recherche textuelle littérale."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def generate_delivery_pin() -> str:
    """Génère un code PIN numérique aléatoire à 6 chiffres."""
    return f"{secrets.randbelow(900000) + 100000}"


def build_tracking_snapshot(delivery: Delivery, event: str = "snapshot") -> dict[str, Any]:
    """Construit la charge utile JSON unifiée de suivi temps réel pour une livraison."""
    return {
        "event": event,
        "order_id": delivery.order_id,
        "delivery_id": delivery.id,
        "status": delivery.status.value,
        "courier_name": delivery.courier_name,
        "zone": delivery.zone,
        "destination_latitude": delivery.destination_latitude,
        "destination_longitude": delivery.destination_longitude,
        "latitude": delivery.last_latitude,
        "longitude": delivery.last_longitude,
        "last_location_at": delivery.last_location_at.isoformat() if delivery.last_location_at else None,
        "confirmed_at": delivery.confirmed_at.isoformat() if delivery.confirmed_at else None,
        "proof_image_url": delivery.proof_image_url,
    }


class DeliveryTrackingHub:
    """Gestionnaire borné de connexions WebSocket groupées par identifiant de commande."""

    def __init__(
        self,
        *,
        max_connections_per_order: int = DEFAULT_MAX_WS_PER_ORDER,
        max_total_connections: int = DEFAULT_MAX_WS_TOTAL,
    ) -> None:
        """Initialise le registre des abonnés WebSocket et ses limites de capacité."""
        self._connections: dict[int, set[WebSocket]] = defaultdict(set)
        self.max_connections_per_order = max_connections_per_order
        self.max_total_connections = max_total_connections

    def can_accept(self, order_id: int) -> bool:
        """Vérifie si une nouvelle connexion WebSocket respecte les plafonds par commande et global."""
        if len(self._connections.get(order_id, ())) >= self.max_connections_per_order:
            return False
        return self.active_connections_count() < self.max_total_connections

    def register(self, order_id: int, websocket: WebSocket) -> bool:
        """Enregistre un WebSocket déjà accepté si les limites de capacité le permettent."""
        if not self.can_accept(order_id):
            return False
        self._connections[order_id].add(websocket)
        return True

    async def connect(self, order_id: int, websocket: WebSocket) -> bool:
        """Accepte une connexion WebSocket et l'abonne aux mises à jour si la capacité est disponible."""
        if not self.can_accept(order_id):
            await websocket.close(code=1013)
            return False
        await websocket.accept()
        self._connections[order_id].add(websocket)
        return True

    def disconnect(self, order_id: int, websocket: WebSocket) -> None:
        """Désabonne une connexion WebSocket fermée."""
        bucket = self._connections.get(order_id)
        if bucket is not None:
            bucket.discard(websocket)
            if not bucket:
                self._connections.pop(order_id, None)

    def active_connections_count(self) -> int:
        """Retourne le nombre total de connexions WebSocket actives."""
        return sum(len(bucket) for bucket in self._connections.values())

    async def broadcast(self, order_id: int, payload: dict[str, Any]) -> None:
        """Diffuse un événement JSON à tous les abonnés actifs d'une commande."""
        bucket = list(self._connections.get(order_id, ()))
        dead: list[WebSocket] = []
        for ws in bucket:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(order_id, ws)


tracking_hub = DeliveryTrackingHub()


def serialize_staff_delivery(delivery: Delivery, staff: User) -> DeliveryOut:
    """Sérialise une livraison back-office en masquant delivery_pin hors admin et commercial."""
    out = DeliveryOut.model_validate(delivery)
    if not (set(staff.role_codes) & STAFF_PIN_VISIBLE_ROLES):
        return out.model_copy(update={"delivery_pin": None})
    return out


def assert_courier_owns_delivery(db: Session, staff: User, delivery: Delivery) -> None:
    """Vérifie que l'utilisateur connecté est admin ou le livreur actif affecté à cette livraison."""
    if "admin" in staff.role_codes:
        return
    courier = db.scalar(select(Courier).where(Courier.user_id == staff.id, Courier.is_active.is_(True)))
    if courier is None or delivery.courier_id != courier.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cette livraison n'est pas assignée à votre compte livreur",
        )


def resolve_tracking_actor(db: Session, token: str) -> tuple[str, User | Customer] | None:
    """Valide un jeton JWT d'accès et retourne le compte actif associé (staff ou customer)."""
    try:
        payload = decode_access_token(token, expected_type="access")
    except jwt.PyJWTError:
        return None

    account_type = payload.get("account_type")
    sub = payload.get("sub")
    if sub is None:
        return None
    try:
        subject_id = int(sub)
    except (TypeError, ValueError):
        return None
    token_ver = payload.get("tv")

    if account_type == "staff":
        user = db.get(User, subject_id)
        if user is not None and user.is_active and token_ver == user.token_version:
            return ("staff", user)
        return None
    if account_type == "customer":
        customer = db.get(Customer, subject_id)
        if customer is not None and customer.is_active and token_ver == customer.token_version:
            return ("customer", customer)
        return None
    return None


def is_actor_authorized_for_order_tracking(
    db: Session,
    actor_type: str,
    actor: User | Customer,
    order: Order,
) -> bool:
    """Vérifie qu'un compte authentifié est autorisé à suivre la livraison de cette commande."""
    if actor_type == "customer":
        return order.customer_id == actor.id

    staff = actor
    assert isinstance(staff, User)
    roles = set(staff.role_codes)
    if roles & STAFF_TRACKING_ALL_ROLES:
        return True
    if "livreur" in roles and order.delivery is not None:
        courier = db.scalar(
            select(Courier).where(Courier.user_id == staff.id, Courier.is_active.is_(True))
        )
        return courier is not None and order.delivery.courier_id == courier.id
    return False


def authorize_tracking_token(db: Session, token: str, order: Order) -> bool:
    """Vérifie qu'un jeton JWT d'accès autorise le suivi de la commande ciblée."""
    resolved = resolve_tracking_actor(db, token)
    if resolved is None:
        return False
    actor_type, actor = resolved
    return is_actor_authorized_for_order_tracking(db, actor_type, actor, order)


def _validate_linkable_courier_user(
    db: Session,
    user_id: int,
    *,
    exclude_courier_id: int | None = None,
) -> None:
    """Vérifie que user_id cible un compte actif de rôle livreur ou admin non déjà lié."""
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Compte utilisateur introuvable")
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible d'associer un compte utilisateur désactivé à un livreur",
        )
    if not (set(user.role_codes) & COURIER_LINKABLE_ROLES):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Le compte utilisateur associé doit posséder le rôle livreur ou admin",
        )
    stmt = select(Courier).where(Courier.user_id == user_id)
    if exclude_courier_id is not None:
        stmt = stmt.where(Courier.id != exclude_courier_id)
    if db.scalar(stmt) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce compte est déjà lié à un livreur")


def list_public_zones(
    db: Session,
    *,
    skip: int = 0,
    limit: int = 50,
) -> tuple[list[DeliveryZone], int]:
    """Retourne les zones de livraison actives et le total correspondant."""
    stmt = select(DeliveryZone).where(DeliveryZone.is_active.is_(True))
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    items = list(db.scalars(stmt.order_by(DeliveryZone.name).offset(skip).limit(limit)).all())
    return items, total


def list_admin_zones(
    db: Session,
    *,
    active_only: bool = False,
    q: str | None = None,
    skip: int = 0,
    limit: int = 50,
) -> tuple[list[DeliveryZone], int]:
    """Retourne l'inventaire back-office filtré des zones de livraison."""
    stmt = select(DeliveryZone)
    if active_only:
        stmt = stmt.where(DeliveryZone.is_active.is_(True))
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip().lower())}%"
        stmt = stmt.where(func.lower(DeliveryZone.name).like(pattern, escape="\\"))
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    items = list(db.scalars(stmt.order_by(DeliveryZone.name).offset(skip).limit(limit)).all())
    return items, total


def create_delivery_zone(
    db: Session,
    payload: DeliveryZoneCreate,
    *,
    admin_user_id: int,
) -> DeliveryZone:
    """Crée une zone tarifaire en garantissant l'unicité insensible à la casse."""
    if db.scalar(select(DeliveryZone).where(func.lower(DeliveryZone.name) == payload.name.lower())) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cette zone existe déjà")
    zone = DeliveryZone(**payload.model_dump())
    db.add(zone)
    try:
        db.flush()
        db.add(
            AuditLog(
                user_id=admin_user_id,
                action="create_delivery_zone",
                entity_type="delivery_zone",
                entity_id=str(zone.id),
                details=f"name={zone.name}, fee={zone.fee}",
            )
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cette zone existe déjà") from exc
    db.refresh(zone)
    return zone


def update_delivery_zone(
    db: Session,
    zone_id: int,
    payload: DeliveryZoneUpdate,
    *,
    admin_user_id: int,
) -> DeliveryZone:
    """Met à jour une zone tarifaire sous verrou SQL avec contrôle d'unicité."""
    zone = db.scalar(select(DeliveryZone).where(DeliveryZone.id == zone_id).with_for_update())
    if zone is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Zone introuvable")
    data = payload.model_dump(exclude_unset=True)
    if "name" in data and data["name"] is not None:
        existing_zone = db.scalar(
            select(DeliveryZone).where(
                func.lower(DeliveryZone.name) == str(data["name"]).lower(),
                DeliveryZone.id != zone.id,
            )
        )
        if existing_zone is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cette zone existe déjà")
    for field, value in data.items():
        setattr(zone, field, value)
    db.add(
        AuditLog(
            user_id=admin_user_id,
            action="update_delivery_zone",
            entity_type="delivery_zone",
            entity_id=str(zone.id),
        )
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cette zone existe déjà") from exc
    db.refresh(zone)
    return zone


def delete_delivery_zone(
    db: Session,
    zone_id: int,
    *,
    admin_user_id: int,
) -> None:
    """Supprime une zone inutilisée ou refuse en 409 si au moins une livraison la référence."""
    zone = db.scalar(select(DeliveryZone).where(DeliveryZone.id == zone_id).with_for_update())
    if zone is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Zone introuvable")
    linked = db.scalar(select(Delivery.id).where(Delivery.zone_id == zone.id).limit(1))
    if linked is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Impossible de supprimer une zone référencée par des livraisons. Désactivez-la via is_active=false.",
        )
    zone_name = zone.name
    db.delete(zone)
    db.add(
        AuditLog(
            user_id=admin_user_id,
            action="delete_delivery_zone",
            entity_type="delivery_zone",
            entity_id=str(zone_id),
            details=f"name={zone_name}",
        )
    )
    db.commit()


def list_couriers(
    db: Session,
    *,
    active_only: bool = True,
    q: str | None = None,
    skip: int = 0,
    limit: int = 50,
) -> tuple[list[Courier], int]:
    """Retourne la liste filtrée et paginée des livreurs enregistrés."""
    stmt = select(Courier)
    if active_only:
        stmt = stmt.where(Courier.is_active.is_(True))
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip().lower())}%"
        stmt = stmt.where(
            or_(
                func.lower(Courier.full_name).like(pattern, escape="\\"),
                func.lower(Courier.phone).like(pattern, escape="\\"),
                func.lower(func.coalesce(Courier.vehicle_type, "")).like(pattern, escape="\\"),
            )
        )
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    items = list(db.scalars(stmt.order_by(Courier.full_name).offset(skip).limit(limit)).all())
    return items, total


def create_courier(
    db: Session,
    payload: CourierCreate,
    *,
    staff_user_id: int,
) -> Courier:
    """Enregistre un nouveau livreur en validant unicité, téléphone E.164 et compte associé."""
    if db.scalar(select(Courier).where(Courier.phone == payload.phone)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce numéro de livreur existe déjà")
    if payload.user_id is not None:
        _validate_linkable_courier_user(db, payload.user_id)
    courier = Courier(**payload.model_dump())
    db.add(courier)
    try:
        db.flush()
        db.add(
            AuditLog(
                user_id=staff_user_id,
                action="create_courier",
                entity_type="courier",
                entity_id=str(courier.id),
                details=f"phone={courier.phone}, user_id={courier.user_id}",
            )
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflit d'unicité sur le téléphone ou le compte utilisateur du livreur",
        ) from exc
    db.refresh(courier)
    return courier


def update_courier(
    db: Session,
    courier_id: int,
    payload: CourierUpdate,
    *,
    staff_user_id: int,
) -> Courier:
    """Met à jour un profil livreur sous verrou SQL."""
    courier = db.scalar(select(Courier).where(Courier.id == courier_id).with_for_update())
    if courier is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livreur introuvable")
    data = payload.model_dump(exclude_unset=True)
    if "phone" in data and data["phone"] is not None:
        existing_phone = db.scalar(
            select(Courier).where(Courier.phone == data["phone"], Courier.id != courier.id)
        )
        if existing_phone is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce numéro de livreur existe déjà")
    if "user_id" in data and data["user_id"] is not None:
        _validate_linkable_courier_user(db, int(data["user_id"]), exclude_courier_id=courier.id)
    for field, value in data.items():
        setattr(courier, field, value)
    db.add(
        AuditLog(
            user_id=staff_user_id,
            action="update_courier",
            entity_type="courier",
            entity_id=str(courier.id),
        )
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflit d'unicité sur le téléphone ou le compte utilisateur du livreur",
        ) from exc
    db.refresh(courier)
    return courier


def delete_courier(
    db: Session,
    courier_id: int,
    *,
    staff_user_id: int,
) -> None:
    """Supprime un livreur inutilisé ou refuse en 409 s'il est lié à des livraisons."""
    courier = db.scalar(select(Courier).where(Courier.id == courier_id).with_for_update())
    if courier is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livreur introuvable")
    linked = db.scalar(select(Delivery.id).where(Delivery.courier_id == courier.id).limit(1))
    if linked is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Impossible de supprimer un livreur associé à des livraisons. Désactivez-le via is_active=false.",
        )
    courier_name = courier.full_name
    db.delete(courier)
    db.add(
        AuditLog(
            user_id=staff_user_id,
            action="delete_courier",
            entity_type="courier",
            entity_id=str(courier_id),
            details=f"full_name={courier_name}",
        )
    )
    db.commit()


def list_deliveries(
    db: Session,
    *,
    status_filter: DeliveryStatus | None = None,
    courier_id: int | None = None,
    zone_id: int | None = None,
    order_id: int | None = None,
    q: str | None = None,
    skip: int = 0,
    limit: int = 50,
) -> tuple[list[Delivery], int]:
    """Retourne les livraisons filtrées et paginées pour le back-office."""
    stmt = select(Delivery)
    if status_filter is not None:
        stmt = stmt.where(Delivery.status == status_filter)
    if courier_id is not None:
        stmt = stmt.where(Delivery.courier_id == courier_id)
    if zone_id is not None:
        stmt = stmt.where(Delivery.zone_id == zone_id)
    if order_id is not None:
        stmt = stmt.where(Delivery.order_id == order_id)
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip().lower())}%"
        stmt = stmt.where(
            or_(
                func.lower(Delivery.recipient_name).like(pattern, escape="\\"),
                func.lower(Delivery.recipient_phone).like(pattern, escape="\\"),
                func.lower(Delivery.address).like(pattern, escape="\\"),
                func.lower(func.coalesce(Delivery.zone, "")).like(pattern, escape="\\"),
                func.lower(func.coalesce(Delivery.courier_name, "")).like(pattern, escape="\\"),
            )
        )
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    items = list(db.scalars(stmt.order_by(Delivery.id.desc()).offset(skip).limit(limit)).all())
    return items, total


def get_delivery_or_404(db: Session, delivery_id: int) -> Delivery:
    """Retourne une livraison par identifiant ou lève une erreur 404."""
    delivery = db.get(Delivery, delivery_id)
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable")
    return delivery


def list_courier_assigned_deliveries(
    db: Session,
    *,
    staff: User,
    status_filter: DeliveryStatus | None = None,
    skip: int = 0,
    limit: int = 50,
) -> tuple[list[Delivery], int]:
    """Retourne les livraisons assignées au profil livreur actif de l'utilisateur connecté."""
    courier = db.scalar(select(Courier).where(Courier.user_id == staff.id, Courier.is_active.is_(True)))
    if courier is None:
        return [], 0
    stmt = select(Delivery).where(Delivery.courier_id == courier.id)
    if status_filter is not None:
        stmt = stmt.where(Delivery.status == status_filter)
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    items = list(db.scalars(stmt.order_by(Delivery.id.desc()).offset(skip).limit(limit)).all())
    return items, total


def start_delivery(db: Session, delivery_id: int, *, staff: User) -> Delivery:
    """Démarre une livraison (en_cours) sous verrou SQL et synchronise la commande."""
    delivery = db.scalar(select(Delivery).where(Delivery.id == delivery_id).with_for_update())
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable")
    assert_courier_owns_delivery(db, staff, delivery)

    if delivery.status not in (DeliveryStatus.PENDING, DeliveryStatus.ASSIGNED):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Impossible de démarrer une livraison au statut '{delivery.status.value}'",
        )

    if delivery.order is not None and delivery.order.status not in (
        OrderStatus.READY,
        OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP,
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Impossible de démarrer la livraison tant que la commande est au statut "
                f"'{delivery.order.status.value}' (statut requis : prete)"
            ),
        )

    delivery.status = DeliveryStatus.IN_TRANSIT
    if delivery.order is not None and delivery.order.status == OrderStatus.READY:
        order_service.transition_order_status(
            db,
            delivery.order.id,
            OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP,
            staff.id,
            commit=False,
        )

    db.add(
        AuditLog(
            user_id=staff.id,
            action="start_delivery",
            entity_type="delivery",
            entity_id=str(delivery.id),
        )
    )
    db.commit()
    db.refresh(delivery)
    return delivery


def push_delivery_location(
    db: Session,
    delivery_id: int,
    payload: LocationUpdateRequest,
    *,
    staff: User,
) -> tuple[Delivery, dict[str, Any]]:
    """Enregistre la position GPS du livreur en cours de tournée sous verrou SQL."""
    delivery = db.scalar(select(Delivery).where(Delivery.id == delivery_id).with_for_update())
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable")
    assert_courier_owns_delivery(db, staff, delivery)

    if delivery.status != DeliveryStatus.IN_TRANSIT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La mise à jour GPS n'est autorisée que lorsque la livraison est en cours",
        )

    delivery.last_latitude = payload.latitude
    delivery.last_longitude = payload.longitude
    delivery.last_location_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(delivery)
    return delivery, build_tracking_snapshot(delivery, event="location")


def confirm_delivery(
    db: Session,
    delivery_id: int,
    payload: DeliveryConfirmRequest,
    *,
    staff: User,
) -> Delivery:
    """Confirme la remise au client sous verrou SQL après vérification stricte d'état et de PIN."""
    delivery = db.scalar(select(Delivery).where(Delivery.id == delivery_id).with_for_update())
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable")
    assert_courier_owns_delivery(db, staff, delivery)

    if delivery.status == DeliveryStatus.DELIVERED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cette livraison est déjà confirmée")
    if delivery.status == DeliveryStatus.FAILED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible de confirmer une livraison en échec",
        )
    if delivery.order is None or delivery.order.status in (OrderStatus.CANCELLED, OrderStatus.REFUSED):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible de confirmer la livraison d'une commande annulée ou refusée",
        )
    if delivery.order.status not in (OrderStatus.READY, OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Impossible de confirmer la livraison tant que la commande est au statut "
                f"'{delivery.order.status.value}' (statut requis : prete ou en_livraison_ou_retrait)"
            ),
        )
    if not delivery.delivery_pin:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Aucun code PIN de confirmation n'est configuré pour cette livraison",
        )

    pin_rate_key = f"delivery_pin:{delivery.id}"
    login_rate_limiter.check(pin_rate_key)

    if not hmac.compare_digest(payload.pin.strip(), delivery.delivery_pin):
        login_rate_limiter.record_failure(pin_rate_key)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Code PIN de confirmation incorrect")

    login_rate_limiter.reset(pin_rate_key)
    delivery.status = DeliveryStatus.DELIVERED
    delivery.confirmed_at = datetime.now(timezone.utc)
    if payload.proof_image_url:
        delivery.proof_image_url = payload.proof_image_url

    order_service.transition_order_status(
        db,
        delivery.order.id,
        OrderStatus.DELIVERED_OR_PICKED_UP,
        staff.id,
        commit=False,
        allow_delivery_direct_complete=True,
    )

    db.add(
        AuditLog(
            user_id=staff.id,
            action="confirm_delivery",
            entity_type="delivery",
            entity_id=str(delivery.id),
            details=f"order_id={delivery.order_id}",
        )
    )
    db.commit()
    db.refresh(delivery)
    return delivery


def fail_delivery(
    db: Session,
    delivery_id: int,
    payload: DeliveryFailRequest,
    *,
    staff: User,
) -> Delivery:
    """Enregistre un échec de livraison déclaré par le livreur assigné (ou un admin) avec motif."""
    delivery = db.scalar(select(Delivery).where(Delivery.id == delivery_id).with_for_update())
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable")
    assert_courier_owns_delivery(db, staff, delivery)

    if delivery.status not in (DeliveryStatus.ASSIGNED, DeliveryStatus.IN_TRANSIT):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Impossible de déclarer un échec sur une livraison au statut '{delivery.status.value}'",
        )
    if delivery.order is not None and delivery.order.status in (
        OrderStatus.DELIVERED_OR_PICKED_UP,
        OrderStatus.COMPLETED,
        OrderStatus.CANCELLED,
        OrderStatus.REFUSED,
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible de déclarer un échec sur une commande déjà clôturée ou annulée",
        )

    delivery.status = DeliveryStatus.FAILED
    db.add(
        AuditLog(
            user_id=staff.id,
            action="fail_delivery",
            entity_type="delivery",
            entity_id=str(delivery.id),
            details=f"order_id={delivery.order_id}, reason={payload.reason}",
        )
    )
    db.commit()
    db.refresh(delivery)
    return delivery


def update_delivery(
    db: Session,
    delivery_id: int,
    payload: DeliveryUpdate,
    *,
    staff: User,
) -> Delivery:
    """Met à jour une livraison sous verrou SQL en appliquant la machine à états et l'audit."""
    delivery = db.scalar(select(Delivery).where(Delivery.id == delivery_id).with_for_update())
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable")

    if delivery.status == DeliveryStatus.DELIVERED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible de modifier une livraison déjà livrée",
        )
    if delivery.order is not None and delivery.order.status in (OrderStatus.CANCELLED, OrderStatus.REFUSED):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible de modifier la livraison d'une commande annulée ou refusée",
        )

    data = payload.model_dump(exclude_unset=True)
    target_status: DeliveryStatus | None = data.pop("status", None)

    if target_status == DeliveryStatus.DELIVERED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Utilisez l'endpoint de confirmation par code PIN (/confirm) pour clôturer une livraison",
        )

    if "courier_id" in data:
        new_courier_id = data.pop("courier_id")
        if new_courier_id is None:
            if delivery.status == DeliveryStatus.IN_TRANSIT:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Impossible de désassigner un livreur pendant une livraison en cours",
                )
            delivery.courier_id = None
            delivery.courier_name = None
            data.pop("courier_name", None)
            if delivery.status == DeliveryStatus.ASSIGNED and target_status is None:
                delivery.status = DeliveryStatus.PENDING
        else:
            courier = db.get(Courier, new_courier_id)
            if courier is None or not courier.is_active:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livreur introuvable ou inactif")
            delivery.courier_id = courier.id
            delivery.courier_name = courier.full_name
            data.pop("courier_name", None)
            if delivery.status in (DeliveryStatus.PENDING, DeliveryStatus.FAILED) and target_status is None:
                delivery.status = DeliveryStatus.ASSIGNED

    if target_status is not None and target_status != delivery.status:
        allowed = ALLOWED_DELIVERY_TRANSITIONS.get(delivery.status, frozenset())
        if target_status not in allowed:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Transition de livraison non autorisée : '{delivery.status.value}' -> '{target_status.value}'",
            )
        if target_status == DeliveryStatus.IN_TRANSIT:
            if delivery.order is not None and delivery.order.status not in (
                OrderStatus.READY,
                OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP,
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Impossible de démarrer la livraison tant que la commande est au statut "
                        f"'{delivery.order.status.value}' (statut requis : prete)"
                    ),
                )
            if delivery.order is not None and delivery.order.status == OrderStatus.READY:
                order_service.transition_order_status(
                    db,
                    delivery.order.id,
                    OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP,
                    staff.id,
                    commit=False,
                )
        delivery.status = target_status

    for field, value in data.items():
        setattr(delivery, field, value)

    db.add(
        AuditLog(
            user_id=staff.id,
            action="update_delivery",
            entity_type="delivery",
            entity_id=str(delivery.id),
            details=f"status={delivery.status.value}, courier_id={delivery.courier_id}",
        )
    )
    db.commit()
    db.refresh(delivery)
    return delivery
