"""Modèle SQLAlchemy des paiements, acomptes et soldes clients.

Ce module définit la table payments ainsi que les moyens et statuts de paiement
avec contrainte de montant strictement positif.
"""

from datetime import datetime
from decimal import Decimal
import enum
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, utcnow

if TYPE_CHECKING:
    from app.modules.orders.models import Order


class PaymentMethod(str, enum.Enum):
    """Moyen d'encaissement accepté par l'atelier."""

    CASH = "especes"
    MOBILE_MONEY = "mobile_money"


class PaymentStatus(str, enum.Enum):
    """Statut de validation d'un paiement."""

    PENDING = "en_attente"
    CONFIRMED = "confirme"
    REJECTED = "rejete"
    CANCELLED = "annule"
    REFUNDED = "rembourse"


class Payment(Base, TimestampMixin):
    """Opération de paiement liée à une commande."""

    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_payments_amount_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    reference: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    order_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    recorded_by_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    method: Mapped[PaymentMethod] = mapped_column(
        Enum(PaymentMethod, native_enum=False), nullable=False
    )
    status: Mapped[PaymentStatus] = mapped_column(
        Enum(PaymentStatus, native_enum=False), default=PaymentStatus.CONFIRMED, nullable=False
    )
    external_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    provider_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    provider_transaction_id: Mapped[str | None] = mapped_column(
        String(128), unique=True, nullable=True, index=True
    )
    checkout_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    provider_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    order: Mapped["Order"] = relationship("Order", back_populates="payments")
