"""Modèles SQLAlchemy du planning de fabrication atelier.

Ce module définit les capacités journalières, les fournées de production
(lots planifiés) et leurs étapes ordonnées d'exécution.
"""

from datetime import date, datetime
import enum
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.modules.catalog.models import Product
    from app.modules.core_auth.models import User


class ProductionBatchStatus(str, enum.Enum):
    """Cycle de vie d'une fournée de fabrication atelier."""

    PLANNED = "planifiee"
    IN_PROGRESS = "en_cours"
    COMPLETED = "terminee"
    CANCELLED = "annulee"


class ProductionStepStatus(str, enum.Enum):
    """État d'avancement d'une étape de fabrication."""

    TODO = "a_faire"
    IN_PROGRESS = "en_cours"
    DONE = "terminee"
    SKIPPED = "ignoree"


class ProductionSlot(str, enum.Enum):
    """Créneau journalier de fabrication en atelier."""

    MORNING = "matin"
    AFTERNOON = "apres_midi"
    EVENING = "soir"


class ProductionDailyCapacity(Base, TimestampMixin):
    """Capacité maximale de production configurée pour une journée."""

    __tablename__ = "production_daily_capacities"
    __table_args__ = (
        CheckConstraint("max_units > 0", name="ck_production_daily_capacities_max_units_positive"),
        CheckConstraint("max_batches > 0", name="ck_production_daily_capacities_max_batches_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    production_date: Mapped[date] = mapped_column(Date, unique=True, nullable=False, index=True)
    max_units: Mapped[int] = mapped_column(Integer, nullable=False)
    max_batches: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class ProductionBatch(Base, TimestampMixin):
    """Fournée planifiée pour un produit sur une date et un créneau donnés."""

    __tablename__ = "production_batches"
    __table_args__ = (
        CheckConstraint("planned_quantity > 0", name="ck_production_batches_planned_quantity_positive"),
        CheckConstraint("produced_quantity >= 0", name="ck_production_batches_produced_quantity_non_negative"),
        CheckConstraint("waste_quantity >= 0", name="ck_production_batches_waste_quantity_non_negative"),
        CheckConstraint("priority >= 1 AND priority <= 5", name="ck_production_batches_priority_range"),
        Index("ix_production_batches_date_status", "production_date", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    batch_code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    production_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    slot: Mapped[ProductionSlot] = mapped_column(
        Enum(ProductionSlot, native_enum=False),
        default=ProductionSlot.MORNING,
        nullable=False,
    )
    product_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("products.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    order_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    assigned_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    planned_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    produced_quantity: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    waste_quantity: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    status: Mapped[ProductionBatchStatus] = mapped_column(
        Enum(ProductionBatchStatus, native_enum=False),
        default=ProductionBatchStatus.PLANNED,
        nullable=False,
        index=True,
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    product: Mapped["Product"] = relationship("Product", lazy="selectin")
    assigned_user: Mapped["User | None"] = relationship("User", lazy="selectin")
    steps: Mapped[list["ProductionStep"]] = relationship(
        "ProductionStep",
        back_populates="batch",
        cascade="all, delete-orphan",
        order_by="ProductionStep.step_order",
        lazy="selectin",
    )


class ProductionStep(Base, TimestampMixin):
    """Étape ordonnée d'exécution rattachée à une fournée de production."""

    __tablename__ = "production_steps"
    __table_args__ = (
        CheckConstraint("step_order >= 1", name="ck_production_steps_order_positive"),
        CheckConstraint(
            "estimated_minutes IS NULL OR estimated_minutes > 0",
            name="ck_production_steps_estimated_minutes_positive",
        ),
        UniqueConstraint("batch_id", "step_order", name="uq_production_steps_batch_order"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    batch_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("production_batches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(150), nullable=False)
    assigned_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[ProductionStepStatus] = mapped_column(
        Enum(ProductionStepStatus, native_enum=False),
        default=ProductionStepStatus.TODO,
        nullable=False,
    )
    estimated_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    batch: Mapped[ProductionBatch] = relationship("ProductionBatch", back_populates="steps")
    assigned_user: Mapped["User | None"] = relationship("User", lazy="selectin")

