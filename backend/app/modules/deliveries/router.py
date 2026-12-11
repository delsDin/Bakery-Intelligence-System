"""Routeur REST et WebSocket pour les livraisons, le portail livreur et le suivi GPS.

Expose la gestion des zones tarifaires, des livreurs (reliables à un compte
utilisateur), le portail livreur (tournées assignées, démarrage, remontée GPS
et confirmation sécurisée par code PIN client), ainsi que le suivi temps réel
via REST et WebSocket.
"""

from datetime import datetime, timezone
from decimal import Decimal
import hmac

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import bearer_scheme, require_permission
from app.core.database import get_db
from app.core.modules import module_registry, require_module
from app.core.rate_limit import guest_order_rate_limiter, login_rate_limiter
from app.core.security import decode_access_token, validate_safe_image_url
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
from app.modules.customers import notification_service
from app.modules.deliveries.permissions import (
    DELIVERIES_COURIERS_MANAGE,
    DELIVERIES_COURIER_PORTAL,
    DELIVERIES_DISPATCH,
    DELIVERIES_LIST,
    DELIVERIES_ZONES_MANAGE,
)
from app.modules.deliveries.schemas import CourierDeliveryOut, DeliveryOut, DeliveryUpdate
from app.modules.deliveries.service import build_tracking_snapshot, tracking_hub
from app.modules.orders import service as order_service

router = APIRouter(tags=["Livraisons et Suivi GPS"], dependencies=[Depends(require_module("deliveries"))])


class DeliveryZoneCreate(BaseModel):
    """Données de création d'une zone de livraison tarifée."""

    name: str = Field(min_length=2, max_length=120)
    fee: Decimal = Field(ge=0)
    estimated_minutes: int = Field(default=45, ge=0)
    is_active: bool = True


class DeliveryZoneUpdate(BaseModel):
    """Données de mise à jour partielle d'une zone de livraison."""

    name: str | None = None
    fee: Decimal | None = Field(default=None, ge=0)
    estimated_minutes: int | None = Field(default=None, ge=0)
    is_active: bool | None = None


class DeliveryZoneOut(DeliveryZoneCreate):
    """Représentation d'une zone de livraison."""

    model_config = ConfigDict(from_attributes=True)
    id: int


class CourierCreate(BaseModel):
    """Données de création d'un livreur avec liaison optionnelle à un compte utilisateur."""

    user_id: int | None = None
    full_name: str = Field(min_length=2, max_length=150)
    phone: str = Field(min_length=6, max_length=30)
    vehicle_type: str | None = None
    is_active: bool = True


class CourierUpdate(BaseModel):
    """Données de mise à jour partielle d'un livreur."""

    user_id: int | None = None
    full_name: str | None = None
    phone: str | None = None
    vehicle_type: str | None = None
    is_active: bool | None = None


class CourierOut(CourierCreate):
    """Représentation d'un livreur enregistré."""

    model_config = ConfigDict(from_attributes=True)
    id: int


class LocationUpdateRequest(BaseModel):
    """Coordonnées GPS transmises par l'appareil du livreur en cours de tournée."""

    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)


class DeliveryConfirmRequest(BaseModel):
    """Confirmation de remise au client par code PIN et preuve photo optionnelle."""

    pin: str = Field(min_length=4, max_length=10)
    proof_image_url: str | None = Field(default=None, max_length=500)

    @field_validator("proof_image_url")
    @classmethod
    def check_proof_image_url(cls, value: str | None) -> str | None:
        return validate_safe_image_url(value)


def _assert_courier_owns_delivery(db: Session, staff: User, delivery: Delivery) -> None:
    """Vérifie que l'utilisateur connecté est admin ou le livreur affecté à cette livraison."""
    if "admin" in staff.role_codes:
        return
    courier = db.scalar(select(Courier).where(Courier.user_id == staff.id, Courier.is_active.is_(True)))
    if courier is None or delivery.courier_id != courier.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cette livraison n'est pas assignée à votre compte livreur",
        )


def _authorize_tracking_token(db: Session, token: str, order: Order) -> bool:
    """Vérifie qu'un jeton JWT d'accès autorise le suivi de la commande ciblée."""
    try:
        payload = decode_access_token(token, expected_type="access")
    except jwt.PyJWTError:
        return False

    account_type = payload.get("account_type")
    subject_id = int(payload["sub"])
    token_ver = payload.get("tv")

    if account_type == "staff":
        user = db.get(User, subject_id)
        return user is not None and user.is_active and token_ver == user.token_version
    if account_type == "customer":
        customer = db.get(Customer, subject_id)
        return (
            customer is not None
            and customer.is_active
            and token_ver == customer.token_version
            and order.customer_id == customer.id
        )
    return False


@router.get("/api/deliveries/zones", response_model=list[DeliveryZoneOut])
def list_delivery_zones(
    active_only: bool = True,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
):
    """Liste les zones de livraison disponibles et leurs tarifs (accès public paginé)."""
    stmt = select(DeliveryZone)
    if active_only:
        stmt = stmt.where(DeliveryZone.is_active.is_(True))
    return list(db.scalars(stmt.order_by(DeliveryZone.name).offset(skip).limit(limit)).all())


@router.post("/api/deliveries/zones", response_model=DeliveryZoneOut, status_code=status.HTTP_201_CREATED)
def create_delivery_zone(
    payload: DeliveryZoneCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(DELIVERIES_ZONES_MANAGE)),
):
    """Crée une nouvelle zone tarifaire de livraison."""
    if db.scalar(select(DeliveryZone).where(DeliveryZone.name == payload.name)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cette zone existe déjà")
    zone = DeliveryZone(**payload.model_dump())
    db.add(zone)
    db.commit()
    db.refresh(zone)
    return zone


@router.patch("/api/deliveries/zones/{zone_id}", response_model=DeliveryZoneOut)
def update_delivery_zone(
    zone_id: int,
    payload: DeliveryZoneUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(DELIVERIES_ZONES_MANAGE)),
):
    """Met à jour le tarif ou le statut d'une zone de livraison."""
    zone = db.get(DeliveryZone, zone_id)
    if zone is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Zone introuvable")
    data = payload.model_dump(exclude_unset=True)
    if "name" in data and data["name"] is not None:
        existing_zone = db.scalar(
            select(DeliveryZone).where(DeliveryZone.name == data["name"], DeliveryZone.id != zone.id)
        )
        if existing_zone is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cette zone existe déjà")
    for field, value in data.items():
        setattr(zone, field, value)
    db.commit()
    db.refresh(zone)
    return zone


class TrackingSnapshotOut(BaseModel):
    """Instantané de statut et de position GPS d'une livraison."""

    event: str
    delivery_id: int
    order_id: int
    status: str
    courier_name: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    last_location_at: str | None = None
    confirmed_at: str | None = None
    proof_image_url: str | None = None


@router.get("/api/deliveries/couriers", response_model=list[CourierOut])
def list_couriers(
    active_only: bool = True,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(DELIVERIES_COURIERS_MANAGE)),
):
    """Liste les livreurs enregistrés (paginés)."""
    stmt = select(Courier)
    if active_only:
        stmt = stmt.where(Courier.is_active.is_(True))
    return list(db.scalars(stmt.order_by(Courier.full_name).offset(skip).limit(limit)).all())


@router.post("/api/deliveries/couriers", response_model=CourierOut, status_code=status.HTTP_201_CREATED)
def create_courier(
    payload: CourierCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(DELIVERIES_COURIERS_MANAGE)),
):
    """Enregistre un nouveau livreur et vérifie l'unicité du téléphone et de user_id."""
    if db.scalar(select(Courier).where(Courier.phone == payload.phone)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce numéro de livreur existe déjà")
    if payload.user_id is not None:
        if db.get(User, payload.user_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Compte utilisateur introuvable")
        if db.scalar(select(Courier).where(Courier.user_id == payload.user_id)) is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce compte est déjà lié à un livreur")
    courier = Courier(**payload.model_dump())
    db.add(courier)
    db.commit()
    db.refresh(courier)
    return courier


@router.patch("/api/deliveries/couriers/{courier_id}", response_model=CourierOut)
def update_courier(
    courier_id: int,
    payload: CourierUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(DELIVERIES_COURIERS_MANAGE)),
):
    """Met à jour les informations d'un livreur."""
    courier = db.get(Courier, courier_id)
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
        if db.get(User, data["user_id"]) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Compte utilisateur introuvable")
        existing_user_link = db.scalar(
            select(Courier).where(Courier.user_id == data["user_id"], Courier.id != courier.id)
        )
        if existing_user_link is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce compte est déjà lié à un livreur")
    for field, value in data.items():
        setattr(courier, field, value)
    db.commit()
    db.refresh(courier)
    return courier


@router.get("/api/deliveries/courier/mine", response_model=list[CourierDeliveryOut])
def list_my_assigned_deliveries(
    status_filter: DeliveryStatus | None = None,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIER_PORTAL)),
):
    """Liste les livraisons assignées au compte livreur connecté (sans exposer le PIN client)."""
    courier = db.scalar(select(Courier).where(Courier.user_id == staff.id, Courier.is_active.is_(True)))
    if courier is None:
        return []
    stmt = select(Delivery).where(Delivery.courier_id == courier.id)
    if status_filter is not None:
        stmt = stmt.where(Delivery.status == status_filter)
    return list(db.scalars(stmt.order_by(Delivery.id.desc()).offset(skip).limit(limit)).all())


@router.post("/api/deliveries/{delivery_id}/start", response_model=CourierDeliveryOut)
async def start_delivery(
    delivery_id: int,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIER_PORTAL)),
):
    """Démarre la livraison (en_cours), met la commande en livraison et notifie les abonnés."""
    delivery = db.get(Delivery, delivery_id)
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable")
    _assert_courier_owns_delivery(db, staff, delivery)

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

    await tracking_hub.broadcast(delivery.order_id, build_tracking_snapshot(delivery, event="started"))
    return delivery


@router.post("/api/deliveries/{delivery_id}/location", response_model=TrackingSnapshotOut)
async def push_delivery_location(
    delivery_id: int,
    payload: LocationUpdateRequest,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIER_PORTAL)),
):
    """Enregistre la position GPS du livreur en cours de tournée et la diffuse en temps réel."""
    delivery = db.get(Delivery, delivery_id)
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable")
    _assert_courier_owns_delivery(db, staff, delivery)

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

    snapshot = build_tracking_snapshot(delivery, event="location")
    await tracking_hub.broadcast(delivery.order_id, snapshot)
    return snapshot


@router.post("/api/deliveries/{delivery_id}/confirm", response_model=CourierDeliveryOut)
async def confirm_delivery(
    delivery_id: int,
    payload: DeliveryConfirmRequest,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIER_PORTAL)),
):
    """Confirme la remise au client après vérification sécurisée du code PIN et clôture le suivi GPS."""
    delivery = db.get(Delivery, delivery_id)
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable")
    _assert_courier_owns_delivery(db, staff, delivery)

    if delivery.status == DeliveryStatus.DELIVERED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cette livraison est déjà confirmée")

    pin_rate_key = f"delivery_pin:{delivery.id}"
    login_rate_limiter.check(pin_rate_key)

    if delivery.delivery_pin and not hmac.compare_digest(payload.pin.strip(), delivery.delivery_pin):
        login_rate_limiter.record_failure(pin_rate_key)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Code PIN de confirmation incorrect")

    login_rate_limiter.reset(pin_rate_key)
    delivery.status = DeliveryStatus.DELIVERED
    delivery.confirmed_at = datetime.now(timezone.utc)
    if payload.proof_image_url:
        delivery.proof_image_url = payload.proof_image_url

    if delivery.order is not None and delivery.order.status in (
        OrderStatus.READY,
        OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP,
    ):
        order_service.transition_order_status(
            db,
            delivery.order.id,
            OrderStatus.DELIVERED_OR_PICKED_UP,
            staff.id,
            commit=False,
            allow_delivery_direct_complete=True,
        )
    elif delivery.order is not None and delivery.order.status not in (
        OrderStatus.DELIVERED_OR_PICKED_UP,
        OrderStatus.COMPLETED,
        OrderStatus.CANCELLED,
        OrderStatus.REFUSED,
    ):
        delivery.order.status = OrderStatus.DELIVERED_OR_PICKED_UP
        notification_service.notify_order_status_changed(
            db, delivery.order, OrderStatus.DELIVERED_OR_PICKED_UP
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

    await tracking_hub.broadcast(delivery.order_id, build_tracking_snapshot(delivery, event="delivered"))
    return delivery


@router.get("/api/deliveries/order/{order_id}/tracking", response_model=TrackingSnapshotOut)
def get_order_tracking(
    order_id: int,
    request: Request,
    guest_token: str | None = Query(default=None, description="Jeton de suivi pour une commande invité"),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
):
    """Retourne l'état et la dernière position GPS d'une livraison pour le client, l'invité ou le staff."""
    order = db.get(Order, order_id)
    if order is None or order.delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable pour cette commande")

    if guest_token is not None:
        forwarded = request.headers.get("X-Forwarded-For")
        ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "unknown")
        rate_key = f"guest_track:{ip}"
        guest_order_rate_limiter.check(rate_key, detail="Trop de tentatives d'accès au suivi invité.")
        if order.guest_access_token and hmac.compare_digest(guest_token.strip(), order.guest_access_token):
            return build_tracking_snapshot(order.delivery, event="snapshot")
        guest_order_rate_limiter.record_failure(rate_key)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès non autorisé à ce suivi")

    if credentials is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentification requise")

    if not _authorize_tracking_token(db, credentials.credentials, order):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès non autorisé à ce suivi")

    return build_tracking_snapshot(order.delivery, event="snapshot")


@router.websocket("/api/ws/deliveries/{order_id}")
async def websocket_order_tracking(
    websocket: WebSocket,
    order_id: int,
    token: str | None = Query(default=None, description="Jeton JWT optionnel si non envoyé par message auth"),
    db: Session = Depends(get_db),
):
    """Flux WebSocket diffusant en temps réel la position GPS et les statuts d'une livraison.

    Accepte le jeton JWT soit via un premier message JSON {'type': 'auth', 'token': '...'}
    (recommandé pour ne pas exposer le jeton dans les URL), soit en paramètre de requête.
    """
    if not module_registry.is_enabled("deliveries"):
        await websocket.close(code=1008)
        return

    order = db.get(Order, order_id)
    if order is None or order.delivery is None:
        await websocket.close(code=1008)
        return

    if token is not None:
        if not _authorize_tracking_token(db, token, order):
            await websocket.close(code=1008)
            return
        await tracking_hub.connect(order_id, websocket)
    else:
        await websocket.accept()
        try:
            auth_msg = await websocket.receive_json()
        except Exception:
            await websocket.close(code=1008)
            return
        msg_token = str(auth_msg.get("token", "")) if isinstance(auth_msg, dict) and auth_msg.get("type") == "auth" else ""
        if not msg_token or not _authorize_tracking_token(db, msg_token, order):
            await websocket.close(code=1008)
            return
        tracking_hub._connections[order_id].add(websocket)

    try:
        await websocket.send_json(build_tracking_snapshot(order.delivery, event="snapshot"))
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        tracking_hub.disconnect(order_id, websocket)
    except Exception:
        tracking_hub.disconnect(order_id, websocket)


@router.get("/api/deliveries", response_model=list[DeliveryOut])
def list_deliveries(
    status_filter: DeliveryStatus | None = None,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(DELIVERIES_LIST)),
):
    """Liste les livraisons avec filtrage par statut et pagination."""
    stmt = select(Delivery)
    if status_filter is not None:
        stmt = stmt.where(Delivery.status == status_filter)
    return list(db.scalars(stmt.order_by(Delivery.id.desc()).offset(skip).limit(limit)).all())


@router.patch("/api/deliveries/{delivery_id}", response_model=DeliveryOut)
def update_delivery(
    delivery_id: int,
    payload: DeliveryUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(DELIVERIES_DISPATCH)),
):
    """Met à jour une livraison et affecte un livreur si courier_id est fourni."""
    delivery = db.get(Delivery, delivery_id)
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable")

    data = payload.model_dump(exclude_unset=True)
    if "courier_id" in data and data["courier_id"] is not None:
        courier = db.get(Courier, data["courier_id"])
        if courier is None or not courier.is_active:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livreur introuvable ou inactif")
        delivery.courier_id = courier.id
        delivery.courier_name = courier.full_name
        if delivery.status == DeliveryStatus.PENDING and "status" not in data:
            delivery.status = DeliveryStatus.ASSIGNED
        data.pop("courier_id", None)
        data.pop("courier_name", None)

    for field, value in data.items():
        setattr(delivery, field, value)
    db.commit()
    db.refresh(delivery)
    return delivery
