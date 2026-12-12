"""Routeur REST et WebSocket pour les livraisons, le portail livreur et le suivi GPS.

Expose la gestion des zones tarifaires, des livreurs (reliables à un compte
utilisateur), le portail livreur (tournées assignées, démarrage, remontée GPS
et confirmation sécurisée par code PIN client), ainsi que le suivi temps réel
via REST et WebSocket.
"""

import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import hmac
import math
from typing import Any, Iterator

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import bearer_scheme, require_permission
from app.core.database import get_db
from app.core.modules import module_registry, require_module
from app.core.rate_limit import get_client_ip, guest_order_rate_limiter, login_rate_limiter
from app.core.security import decode_access_token, validate_e164_phone, validate_safe_image_url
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
from app.modules.deliveries.permissions import (
    DELIVERIES_COURIERS_MANAGE,
    DELIVERIES_COURIER_PORTAL,
    DELIVERIES_DISPATCH,
    DELIVERIES_LIST,
    DELIVERIES_ZONES_MANAGE,
)
from app.modules.deliveries.schemas import CourierDeliveryOut, DeliveryOut, DeliveryUpdate
from app.modules.deliveries.service import (
    ALLOWED_DELIVERY_TRANSITIONS,
    build_tracking_snapshot,
    tracking_hub,
)
from app.modules.orders import service as order_service

router = APIRouter(tags=["Livraisons et Suivi GPS"], dependencies=[Depends(require_module("deliveries"))])

WS_AUTH_TIMEOUT_SECONDS = 10.0
STAFF_PIN_VISIBLE_ROLES: frozenset[str] = frozenset({"admin", "commercial"})
STAFF_TRACKING_ALL_ROLES: frozenset[str] = frozenset({"admin", "commercial", "production"})


@contextmanager
def _websocket_db_session(websocket: WebSocket) -> Iterator[Session]:
    """Ouvre une session SQLAlchemy éphémère (compatible overrides de test) puis la ferme immédiatement."""
    provider = websocket.app.dependency_overrides.get(get_db, get_db)
    db_gen = provider()
    db = next(db_gen)
    try:
        yield db
    finally:
        try:
            next(db_gen)
        except StopIteration:
            pass
        else:
            db_gen.close()


def _serialize_staff_delivery(delivery: Delivery, staff: User) -> DeliveryOut:
    """Sérialise une livraison back-office en masquant delivery_pin hors admin et commercial."""
    out = DeliveryOut.model_validate(delivery)
    if not (set(staff.role_codes) & STAFF_PIN_VISIBLE_ROLES):
        return out.model_copy(update={"delivery_pin": None})
    return out


MAX_DELIVERY_FEE = Decimal("1000000.00")
MAX_ESTIMATED_MINUTES = 10_080
COURIER_LINKABLE_ROLES: frozenset[str] = frozenset({"livreur", "admin"})


class DeliveryZoneCreate(BaseModel):
    """Données de création d'une zone de livraison tarifée."""

    name: str = Field(min_length=2, max_length=120)
    fee: Decimal = Field(ge=0, le=MAX_DELIVERY_FEE)
    estimated_minutes: int = Field(default=45, ge=0, le=MAX_ESTIMATED_MINUTES)
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        """Nettoie le nom de zone et vérifie qu'il comporte au moins 2 caractères utiles."""
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Le nom de la zone doit contenir au moins 2 caractères")
        return cleaned


class DeliveryZoneUpdate(BaseModel):
    """Données de mise à jour partielle d'une zone de livraison."""

    name: str | None = Field(default=None, max_length=120)
    fee: Decimal | None = Field(default=None, ge=0, le=MAX_DELIVERY_FEE)
    estimated_minutes: int | None = Field(default=None, ge=0, le=MAX_ESTIMATED_MINUTES)
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        """Nettoie le nom de zone lorsqu'il est fourni et rejette les valeurs vides."""
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Le nom de la zone doit contenir au moins 2 caractères")
        return cleaned

    @model_validator(mode="after")
    def reject_explicit_nulls(self) -> "DeliveryZoneUpdate":
        """Rejette les valeurs null explicites sur les champs obligatoires d'une zone."""
        for field_name in ("name", "fee", "estimated_minutes", "is_active"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"Le champ '{field_name}' ne peut pas être null")
        return self


class DeliveryZoneOut(BaseModel):
    """Représentation d'une zone de livraison."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    fee: Decimal
    estimated_minutes: int
    is_active: bool


class CourierCreate(BaseModel):
    """Données de création d'un livreur avec liaison optionnelle à un compte utilisateur."""

    user_id: int | None = Field(default=None, gt=0)
    full_name: str = Field(min_length=2, max_length=150)
    phone: str = Field(min_length=6, max_length=30)
    vehicle_type: str | None = Field(default=None, max_length=60)
    is_active: bool = True

    @field_validator("full_name")
    @classmethod
    def clean_full_name(cls, value: str) -> str:
        """Nettoie le nom complet du livreur et vérifie au moins 2 caractères utiles."""
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Le nom complet du livreur doit contenir au moins 2 caractères")
        return cleaned

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str) -> str:
        """Valide et normalise le numéro de téléphone du livreur au format E.164."""
        return validate_e164_phone(value)

    @field_validator("vehicle_type")
    @classmethod
    def clean_vehicle_type(cls, value: str | None) -> str | None:
        """Nettoie le type de véhicule optionnel."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class CourierUpdate(BaseModel):
    """Données de mise à jour partielle d'un livreur."""

    user_id: int | None = Field(default=None, gt=0)
    full_name: str | None = Field(default=None, max_length=150)
    phone: str | None = Field(default=None, max_length=30)
    vehicle_type: str | None = Field(default=None, max_length=60)
    is_active: bool | None = None

    @field_validator("full_name")
    @classmethod
    def clean_full_name(cls, value: str | None) -> str | None:
        """Nettoie le nom complet lorsqu'il est renseigné et rejette les valeurs vides."""
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Le nom complet du livreur doit contenir au moins 2 caractères")
        return cleaned

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str | None) -> str | None:
        """Valide et normalise le numéro de téléphone lorsqu'il est renseigné."""
        if value is None:
            return None
        return validate_e164_phone(value)

    @field_validator("vehicle_type")
    @classmethod
    def clean_vehicle_type(cls, value: str | None) -> str | None:
        """Nettoie le type de véhicule optionnel."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def reject_explicit_nulls(self) -> "CourierUpdate":
        """Rejette les valeurs null explicites sur les champs obligatoires d'un livreur."""
        for field_name in ("full_name", "phone", "is_active"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"Le champ '{field_name}' ne peut pas être null")
        return self


class CourierOut(BaseModel):
    """Représentation d'un livreur enregistré."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    user_id: int | None = None
    full_name: str
    phone: str
    vehicle_type: str | None = None
    is_active: bool


class LocationUpdateRequest(BaseModel):
    """Coordonnées GPS transmises par l'appareil du livreur en cours de tournée."""

    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)

    @field_validator("latitude", "longitude")
    @classmethod
    def check_finite(cls, value: float) -> float:
        """Rejette toute coordonnée GPS non finie (NaN ou infini)."""
        if not math.isfinite(value):
            raise ValueError("Les coordonnées GPS doivent être des nombres finis")
        return value


class DeliveryConfirmRequest(BaseModel):
    """Confirmation de remise au client par code PIN et preuve photo optionnelle."""

    pin: str = Field(min_length=4, max_length=10)
    proof_image_url: str | None = Field(default=None, max_length=500)

    @field_validator("proof_image_url")
    @classmethod
    def check_proof_image_url(cls, value: str | None) -> str | None:
        """Valide que l'URL de preuve photo utilise un schéma sûr."""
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


def _resolve_tracking_actor(db: Session, token: str) -> tuple[str, User | Customer] | None:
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


def _is_actor_authorized_for_order_tracking(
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


def _authorize_tracking_token(db: Session, token: str, order: Order) -> bool:
    """Vérifie qu'un jeton JWT d'accès autorise le suivi de la commande ciblée."""
    resolved = _resolve_tracking_actor(db, token)
    if resolved is None:
        return False
    actor_type, actor = resolved
    return _is_actor_authorized_for_order_tracking(db, actor_type, actor, order)


@router.get("/api/deliveries/zones", response_model=list[DeliveryZoneOut])
def list_delivery_zones(
    response: Response,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Liste publiquement les zones de livraison actives et leurs tarifs (paginé)."""
    stmt = select(DeliveryZone).where(DeliveryZone.is_active.is_(True))
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    response.headers["X-Total-Count"] = str(total)
    return list(db.scalars(stmt.order_by(DeliveryZone.name).offset(skip).limit(limit)).all())


@router.get("/api/deliveries/zones/admin", response_model=list[DeliveryZoneOut])
def list_admin_delivery_zones(
    response: Response,
    active_only: bool = False,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(DELIVERIES_LIST)),
):
    """Liste complète des zones de livraison (actives et inactives) réservée au personnel."""
    stmt = select(DeliveryZone)
    if active_only:
        stmt = stmt.where(DeliveryZone.is_active.is_(True))
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    response.headers["X-Total-Count"] = str(total)
    return list(db.scalars(stmt.order_by(DeliveryZone.name).offset(skip).limit(limit)).all())


def _validate_linkable_courier_user(db: Session, user_id: int, *, exclude_courier_id: int | None = None) -> None:
    """Vérifie que user_id cible un compte actif de rôle livreur/admin non déjà lié."""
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


@router.post("/api/deliveries/zones", response_model=DeliveryZoneOut, status_code=status.HTTP_201_CREATED)
def create_delivery_zone(
    payload: DeliveryZoneCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(DELIVERIES_ZONES_MANAGE)),
):
    """Crée une nouvelle zone tarifaire de livraison avec unicité insensible à la casse."""
    if db.scalar(select(DeliveryZone).where(func.lower(DeliveryZone.name) == payload.name.lower())) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cette zone existe déjà")
    zone = DeliveryZone(**payload.model_dump())
    db.add(zone)
    try:
        db.flush()
        db.add(
            AuditLog(
                user_id=admin.id,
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


@router.patch("/api/deliveries/zones/{zone_id}", response_model=DeliveryZoneOut)
def update_delivery_zone(
    zone_id: int,
    payload: DeliveryZoneUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(DELIVERIES_ZONES_MANAGE)),
):
    """Met à jour le tarif ou le statut d'une zone de livraison sous verrou SQL."""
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
            user_id=admin.id,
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
    response: Response,
    active_only: bool = True,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(DELIVERIES_COURIERS_MANAGE)),
):
    """Liste les livreurs enregistrés avec pagination bornée."""
    stmt = select(Courier)
    if active_only:
        stmt = stmt.where(Courier.is_active.is_(True))
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    response.headers["X-Total-Count"] = str(total)
    return list(db.scalars(stmt.order_by(Courier.full_name).offset(skip).limit(limit)).all())


@router.post("/api/deliveries/couriers", response_model=CourierOut, status_code=status.HTTP_201_CREATED)
def create_courier(
    payload: CourierCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIERS_MANAGE)),
):
    """Enregistre un nouveau livreur en validant l'unicité, le téléphone E.164 et le rôle utilisateur."""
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
                user_id=staff.id,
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


@router.patch("/api/deliveries/couriers/{courier_id}", response_model=CourierOut)
def update_courier(
    courier_id: int,
    payload: CourierUpdate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIERS_MANAGE)),
):
    """Met à jour les informations d'un livreur sous verrou SQL."""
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
            user_id=staff.id,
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


@router.get("/api/deliveries/courier/mine", response_model=list[CourierDeliveryOut])
def list_my_assigned_deliveries(
    response: Response,
    status_filter: DeliveryStatus | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIER_PORTAL)),
):
    """Liste les livraisons assignées au compte livreur connecté (sans exposer le PIN client)."""
    courier = db.scalar(select(Courier).where(Courier.user_id == staff.id, Courier.is_active.is_(True)))
    if courier is None:
        response.headers["X-Total-Count"] = "0"
        return []
    stmt = select(Delivery).where(Delivery.courier_id == courier.id)
    if status_filter is not None:
        stmt = stmt.where(Delivery.status == status_filter)
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    response.headers["X-Total-Count"] = str(total)
    return list(db.scalars(stmt.order_by(Delivery.id.desc()).offset(skip).limit(limit)).all())


@router.post("/api/deliveries/{delivery_id}/start", response_model=CourierDeliveryOut)
async def start_delivery(
    delivery_id: int,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIER_PORTAL)),
):
    """Démarre la livraison (en_cours) sous verrou SQL, met la commande en livraison et notifie les abonnés."""
    delivery = db.scalar(select(Delivery).where(Delivery.id == delivery_id).with_for_update())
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
    delivery = db.scalar(select(Delivery).where(Delivery.id == delivery_id).with_for_update())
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
    """Confirme la remise au client sous verrou SQL après contrôle strict de l'état et du code PIN."""
    delivery = db.scalar(select(Delivery).where(Delivery.id == delivery_id).with_for_update())
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable")
    _assert_courier_owns_delivery(db, staff, delivery)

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

    await tracking_hub.broadcast(delivery.order_id, build_tracking_snapshot(delivery, event="delivered"))
    return delivery


@router.get("/api/deliveries/order/{order_id}/tracking", response_model=TrackingSnapshotOut)
def get_order_tracking(
    order_id: int,
    request: Request,
    guest_token: str | None = Query(default=None, max_length=128, description="Jeton de suivi pour une commande invité"),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
):
    """Retourne l'état et la dernière position GPS d'une livraison pour le client, l'invité ou le staff autorisé."""
    if guest_token is not None:
        rate_key = f"guest_track:{get_client_ip(request)}"
        guest_order_rate_limiter.check(rate_key, detail="Trop de tentatives d'accès au suivi invité.")
        order = db.get(Order, order_id)
        if (
            order is not None
            and order.delivery is not None
            and order.guest_access_token
            and hmac.compare_digest(guest_token.strip(), order.guest_access_token)
        ):
            return build_tracking_snapshot(order.delivery, event="snapshot")
        guest_order_rate_limiter.record_failure(rate_key)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès non autorisé à ce suivi")

    if credentials is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentification requise")

    resolved = _resolve_tracking_actor(db, credentials.credentials)
    if resolved is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès non autorisé à ce suivi")

    actor_type, actor = resolved
    order = db.get(Order, order_id)
    if actor_type == "staff" and isinstance(actor, User) and (set(actor.role_codes) & STAFF_TRACKING_ALL_ROLES):
        if order is None or order.delivery is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable pour cette commande")
        return build_tracking_snapshot(order.delivery, event="snapshot")

    if order is None or order.delivery is None or not _is_actor_authorized_for_order_tracking(db, actor_type, actor, order):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès non autorisé à ce suivi")

    return build_tracking_snapshot(order.delivery, event="snapshot")


def _authenticate_ws_and_snapshot(
    websocket: WebSocket,
    order_id: int,
    *,
    token: str | None = None,
    guest_token: str | None = None,
) -> dict[str, Any] | None:
    """Authentifie une connexion WebSocket et construit son snapshot dans une session DB éphémère."""
    if guest_token is not None:
        rate_key = f"guest_track:{get_client_ip(websocket)}"
        try:
            guest_order_rate_limiter.check(rate_key, detail="Trop de tentatives d'accès au suivi invité.")
        except HTTPException:
            return None
        with _websocket_db_session(websocket) as db:
            order = db.get(Order, order_id)
            if (
                order is not None
                and order.delivery is not None
                and order.guest_access_token
                and hmac.compare_digest(guest_token.strip(), order.guest_access_token)
            ):
                return build_tracking_snapshot(order.delivery, event="snapshot")
        guest_order_rate_limiter.record_failure(rate_key)
        return None

    if not token:
        return None

    with _websocket_db_session(websocket) as db:
        order = db.get(Order, order_id)
        if order is None or order.delivery is None:
            return None
        if not _authorize_tracking_token(db, token, order):
            return None
        return build_tracking_snapshot(order.delivery, event="snapshot")


@router.websocket("/api/ws/deliveries/{order_id}")
async def websocket_order_tracking(
    websocket: WebSocket,
    order_id: int,
    token: str | None = Query(default=None, description="Jeton JWT optionnel si non envoyé par message auth"),
    guest_token: str | None = Query(default=None, max_length=128, description="Jeton de suivi invité optionnel"),
):
    """Flux WebSocket diffusant en temps réel la position GPS et les statuts d'une livraison.

    Libère la session base de données immédiatement après l'authentification et la
    construction du snapshot initial. Accepte un jeton JWT ou un jeton invité
    via le premier message JSON {'type': 'auth', 'token'|'guest_token': '...'}.
    """
    if not module_registry.is_enabled("deliveries"):
        await websocket.close(code=1008)
        return

    if not tracking_hub.can_accept(order_id):
        await websocket.close(code=1013)
        return

    initial_snapshot: dict[str, Any] | None = None
    if token is not None or guest_token is not None:
        initial_snapshot = _authenticate_ws_and_snapshot(
            websocket, order_id, token=token, guest_token=guest_token
        )
        if initial_snapshot is None:
            await websocket.close(code=1008)
            return
        if not await tracking_hub.connect(order_id, websocket):
            return
    else:
        await websocket.accept()
        try:
            auth_msg = await asyncio.wait_for(websocket.receive_json(), timeout=WS_AUTH_TIMEOUT_SECONDS)
        except Exception:
            await websocket.close(code=1008)
            return
        if not isinstance(auth_msg, dict) or auth_msg.get("type") != "auth":
            await websocket.close(code=1008)
            return
        msg_token = str(auth_msg["token"]) if auth_msg.get("token") else None
        msg_guest = str(auth_msg["guest_token"]) if auth_msg.get("guest_token") else None
        initial_snapshot = _authenticate_ws_and_snapshot(
            websocket, order_id, token=msg_token, guest_token=msg_guest
        )
        if initial_snapshot is None:
            await websocket.close(code=1008)
            return
        if not tracking_hub.register(order_id, websocket):
            await websocket.close(code=1013)
            return

    try:
        await websocket.send_json(initial_snapshot)
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        tracking_hub.disconnect(order_id, websocket)
    except Exception:
        tracking_hub.disconnect(order_id, websocket)


@router.get("/api/deliveries", response_model=list[DeliveryOut])
def list_deliveries(
    response: Response,
    status_filter: DeliveryStatus | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_LIST)),
):
    """Liste les livraisons avec filtrage par statut, pagination et masquage PIN hors admin/commercial."""
    stmt = select(Delivery)
    if status_filter is not None:
        stmt = stmt.where(Delivery.status == status_filter)
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    response.headers["X-Total-Count"] = str(total)
    items = list(db.scalars(stmt.order_by(Delivery.id.desc()).offset(skip).limit(limit)).all())
    return [_serialize_staff_delivery(d, staff) for d in items]


@router.patch("/api/deliveries/{delivery_id}", response_model=DeliveryOut)
async def update_delivery(
    delivery_id: int,
    payload: DeliveryUpdate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_DISPATCH)),
):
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

    await tracking_hub.broadcast(delivery.order_id, build_tracking_snapshot(delivery, event="updated"))
    return _serialize_staff_delivery(delivery, staff)
