"""Modèles SQLAlchemy pour les livraisons, zones tarifaires et livreurs.

Ce module définit les tables delivery_zones, couriers et deliveries afin de
tarifer automatiquement les livraisons par zone et d'affecter des livreurs.
"""

from datetime import datetime
from decimal import Decimal
import enum
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.order import Order


class DeliveryStatus(str, enum.Enum):
    """Statut opérationnel d'une livraison."""

    PENDING = "en_attente"
    ASSIGNED = "assignee"
    IN_TRANSIT = "en_cours"
    DELIVERED = "livree"
    FAILED = "echec"


class DeliveryZone(Base, TimestampMixin):
    """Zone géographique desservie avec tarification associée."""

    __tablename__ = "delivery_zones"
    __table_args__ = (
        CheckConstraint("fee >= 0", name="ck_delivery_zones_fee_non_negative"),
        CheckConstraint("estimated_minutes >= 0", name="ck_delivery_zones_minutes_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    fee: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    estimated_minutes: Mapped[int] = mapped_column(Integer, default=45, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Courier(Base, TimestampMixin):
    """Livreur interne ou partenaire de l'atelier."""

    __tablename__ = "couriers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    full_name: Mapped[str] = mapped_column(String(150), nullable=False)
    phone: Mapped[str] = mapped_column(String(30), unique=True, nullable=False, index=True)
    vehicle_type: Mapped[str | None] = mapped_column(String(60), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Delivery(Base, TimestampMixin):
    """Informations de livraison liées à une commande."""

    __tablename__ = "deliveries"
    __table_args__ = (
        CheckConstraint("fee >= 0", name="ck_deliveries_fee_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    order_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("orders.id", ondelete="CASCADE"), unique=True, nullable=False, index=True
    )
    zone_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("delivery_zones.id", name="fk_deliveries_zone_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    courier_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("couriers.id", name="fk_deliveries_courier_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    recipient_name: Mapped[str] = mapped_column(String(150), nullable=False)
    recipient_phone: Mapped[str] = mapped_column(String(30), nullable=False)
    address: Mapped[str] = mapped_column(String(255), nullable=False)
    zone: Mapped[str | None] = mapped_column(String(100), nullable=True)
    instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    fee: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    courier_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[DeliveryStatus] = mapped_column(
        Enum(DeliveryStatus, native_enum=False), default=DeliveryStatus.PENDING, nullable=False
    )

    order: Mapped["Order"] = relationship("Order", back_populates="delivery")
