from datetime import datetime
from decimal import Decimal
import enum

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin


class OrderChannel(str, enum.Enum):
    WEB = "web"
    ATELIER = "atelier"
    WHATSAPP = "whatsapp"
    PHONE = "phone"
    SMS = "sms"


class OrderStatus(str, enum.Enum):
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
    PICKUP = "retrait"
    DELIVERY = "livraison"


class Order(Base, TimestampMixin):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    reference: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    customer_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    created_by_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    promotion_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("promotions.id", ondelete="SET NULL"), nullable=True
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

    # Historisation des prix et conditions commerciales
    subtotal_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    delivery_fee: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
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
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    order_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Snapshot historique
    product_name: Mapped[str] = mapped_column(String(160), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    unit_cost_snapshot: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    options_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    custom_message: Mapped[str | None] = mapped_column(String(255), nullable=True)
    line_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    order: Mapped[Order] = relationship("Order", back_populates="items")

