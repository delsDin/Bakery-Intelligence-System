"""Modèles SQLAlchemy des commandes multicanales et lignes de commande.

Ce module définit les énumérations métier (canaux, statuts, modes de réception),
les tables orders et order_items, les contraintes de montants positifs et les
index composites utilisés par le tableau de bord et le suivi client.
"""

from datetime import datetime
from decimal import Decimal
import enum
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.modules.customers.models import Customer
    from app.modules.deliveries.models import Delivery
    from app.modules.payments.models import Payment


class OrderChannel(str, enum.Enum):
    """Canal d'origine d'une commande."""

    WEB = "web"
    ATELIER = "atelier"
    WHATSAPP = "whatsapp"
    PHONE = "phone"
    SMS = "sms"


class OrderStatus(str, enum.Enum):
    """Statut dans le cycle de vie d'une commande."""

    NEW = "nouvelle"
    CONFIRMED = "confirmee"
    PENDING_PRODUCTION = "en_attente_production"
    IN_PREPARATION = "en_preparation"
    READY = "prete"
    OUT_FOR_DELIVERY_OR_PICKUP = "en_livraison_ou_retrait"
    DELIVERED_OR_PICKED_UP = "livree_ou_retiree"
    COMPLETED = "terminee"
    CANCELLED = "annulee"
    REFUSED = "refusee"


class ReceptionMode(str, enum.Enum):
    """Mode de réception choisi par le client."""

    PICKUP = "retrait"
    DELIVERY = "livraison"


class Order(Base, TimestampMixin):
    """Commande client centralisée avec historisation des montants."""

    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("subtotal_amount >= 0", name="ck_orders_subtotal_non_negative"),
        CheckConstraint("discount_amount >= 0", name="ck_orders_discount_non_negative"),
        CheckConstraint("delivery_fee >= 0", name="ck_orders_delivery_fee_non_negative"),
        CheckConstraint("total_amount >= 0", name="ck_orders_total_non_negative"),
        CheckConstraint("wallet_credit_used >= 0", name="ck_orders_wallet_credit_non_negative"),
        CheckConstraint("paid_amount >= 0", name="ck_orders_paid_non_negative"),
        CheckConstraint("balance_due >= 0", name="ck_orders_balance_non_negative"),
        Index("ix_orders_status_created_at", "status", "created_at"),
        Index("ix_orders_customer_created_at", "customer_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    reference: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    customer_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    created_by_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    promotion_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("promotions.id", ondelete="SET NULL"), nullable=True, index=True
    )

    channel: Mapped[OrderChannel] = mapped_column(
        Enum(OrderChannel, native_enum=False), default=OrderChannel.WEB, nullable=False, index=True
    )
    status: Mapped[OrderStatus] = mapped_column(
        Enum(OrderStatus, native_enum=False), default=OrderStatus.NEW, nullable=False, index=True
    )
    reception_mode: Mapped[ReceptionMode] = mapped_column(
        Enum(ReceptionMode, native_enum=False), default=ReceptionMode.PICKUP, nullable=False
    )

    requested_datetime: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    requested_slot: Mapped[str | None] = mapped_column(String(80), nullable=True)
    special_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_guest_order: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    guest_access_token: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True, index=True)

    # Historisation des prix et conditions commerciales au moment de la commande
    subtotal_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    delivery_fee: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    wallet_credit_used: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=Decimal("0.00"), server_default="0.00", nullable=False
    )
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    paid_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    balance_due: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)

    customer: Mapped["Customer"] = relationship("Customer", back_populates="orders", lazy="selectin")
    items: Mapped[list["OrderItem"]] = relationship(
        "OrderItem", back_populates="order", cascade="all, delete-orphan", lazy="selectin"
    )
    payments: Mapped[list["Payment"]] = relationship(
        "Payment", back_populates="order", cascade="all, delete-orphan", lazy="selectin"
    )
    delivery: Mapped["Delivery | None"] = relationship(
        "Delivery", back_populates="order", uselist=False, cascade="all, delete-orphan", lazy="selectin"
    )


class OrderItem(Base):
    """Ligne de commande avec instantané du prix unitaire et du coût de fabrication."""

    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_order_items_quantity_positive"),
        CheckConstraint("unit_price >= 0", name="ck_order_items_unit_price_non_negative"),
        CheckConstraint("unit_cost_snapshot >= 0", name="ck_order_items_unit_cost_non_negative"),
        CheckConstraint("line_total >= 0", name="ck_order_items_line_total_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    order_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_name: Mapped[str] = mapped_column(String(160), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    unit_cost_snapshot: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    options_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    custom_message: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reference_image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    line_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    order: Mapped[Order] = relationship("Order", back_populates="items")
