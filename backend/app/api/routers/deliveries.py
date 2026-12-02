"""Routeur REST pour les livraisons, les zones tarifaires et les livreurs.

Expose la gestion des zones de livraison (consultation publique et CRUD admin),
le répertoire des livreurs et le suivi/affectation des livraisons de commandes.
"""

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.database import get_db
from app.models import Courier, Delivery, DeliveryStatus, DeliveryZone, User
from app.schemas.order import DeliveryOut, DeliveryUpdate

router = APIRouter(prefix="/api/deliveries", tags=["Livraisons"])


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
    """Données de création d'un livreur."""

    full_name: str = Field(min_length=2, max_length=150)
    phone: str = Field(min_length=6, max_length=30)
    vehicle_type: str | None = None
    is_active: bool = True


class CourierUpdate(BaseModel):
    """Données de mise à jour partielle d'un livreur."""

    full_name: str | None = None
    phone: str | None = None
    vehicle_type: str | None = None
    is_active: bool | None = None


class CourierOut(CourierCreate):
    """Représentation d'un livreur enregistré."""

    model_config = ConfigDict(from_attributes=True)
    id: int


@router.get("/zones", response_model=list[DeliveryZoneOut])
def list_delivery_zones(active_only: bool = True, db: Session = Depends(get_db)):
    """Liste les zones de livraison disponibles et leurs tarifs (accès public)."""
    stmt = select(DeliveryZone)
    if active_only:
        stmt = stmt.where(DeliveryZone.is_active.is_(True))
    return list(db.scalars(stmt.order_by(DeliveryZone.name)).all())


@router.post("/zones", response_model=DeliveryZoneOut, status_code=status.HTTP_201_CREATED)
def create_delivery_zone(
    payload: DeliveryZoneCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin")),
):
    """Crée une nouvelle zone tarifaire de livraison."""
    if db.scalar(select(DeliveryZone).where(DeliveryZone.name == payload.name)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cette zone existe déjà")
    zone = DeliveryZone(**payload.model_dump())
    db.add(zone)
    db.commit()
    db.refresh(zone)
    return zone


@router.patch("/zones/{zone_id}", response_model=DeliveryZoneOut)
def update_delivery_zone(
    zone_id: int,
    payload: DeliveryZoneUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin")),
):
    """Met à jour le tarif ou le statut d'une zone de livraison."""
    zone = db.get(DeliveryZone, zone_id)
    if zone is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Zone introuvable")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(zone, field, value)
    db.commit()
    db.refresh(zone)
    return zone


@router.get("/couriers", response_model=list[CourierOut])
def list_couriers(
    active_only: bool = True,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "commercial")),
):
    """Liste les livreurs enregistrés."""
    stmt = select(Courier)
    if active_only:
        stmt = stmt.where(Courier.is_active.is_(True))
    return list(db.scalars(stmt.order_by(Courier.full_name)).all())


@router.post("/couriers", response_model=CourierOut, status_code=status.HTTP_201_CREATED)
def create_courier(
    payload: CourierCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "commercial")),
):
    """Enregistre un nouveau livreur."""
    if db.scalar(select(Courier).where(Courier.phone == payload.phone)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce numéro de livreur existe déjà")
    courier = Courier(**payload.model_dump())
    db.add(courier)
    db.commit()
    db.refresh(courier)
    return courier


@router.patch("/couriers/{courier_id}", response_model=CourierOut)
def update_courier(
    courier_id: int,
    payload: CourierUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "commercial")),
):
    """Met à jour les informations d'un livreur."""
    courier = db.get(Courier, courier_id)
    if courier is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livreur introuvable")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(courier, field, value)
    db.commit()
    db.refresh(courier)
    return courier


@router.get("", response_model=list[DeliveryOut])
def list_deliveries(
    status_filter: DeliveryStatus | None = None,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "commercial", "production")),
):
    """Liste les livraisons avec filtrage par statut et pagination."""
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
