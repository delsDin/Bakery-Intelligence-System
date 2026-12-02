"""Modèles SQLAlchemy pour le système de parrainage et le portefeuille client.

Définit les tables referrals (suivi des parrainages et récompenses multi-types)
et wallet_transactions (grand livre immuable des crédits et débits non
retirables utilisables exclusivement sur de futures commandes).
"""

from decimal import Decimal
import enum

from sqlalchemy import CheckConstraint, Enum, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class ReferralRewardType(str, enum.Enum):
    """Type de récompense attribuée au parrain."""

    WALLET_CREDIT = "wallet_credit"
    DISCOUNT = "discount"
    GIFT = "gift"


class ReferralStatus(str, enum.Enum):
    """Statut d'un parrainage."""

    PENDING = "en_attente"
    REWARDED = "recompense"
    CANCELLED = "annule"


class WalletTransactionType(str, enum.Enum):
    """Nature d'un mouvement sur le portefeuille client interne."""

    REFERRAL_CREDIT = "credit_parrainage"
    ORDER_DEBIT = "debit_commande"
    ADJUSTMENT = "ajustement"


class Referral(Base, TimestampMixin):
    """Relation de parrainage entre un client parrain et un client filleul."""

    __tablename__ = "referrals"
    __table_args__ = (
        CheckConstraint("referrer_id != referred_id", name="ck_referrals_no_self_referral"),
        CheckConstraint("reward_value >= 0", name="ck_referrals_reward_value_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    referrer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.id", name="fk_referrals_referrer_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    referred_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.id", name="fk_referrals_referred_id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    status: Mapped[ReferralStatus] = mapped_column(
        Enum(ReferralStatus, native_enum=False),
        default=ReferralStatus.PENDING,
        nullable=False,
        index=True,
    )
    reward_type: Mapped[ReferralRewardType | None] = mapped_column(
        Enum(ReferralRewardType, native_enum=False),
        nullable=True,
    )
    reward_value: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    reward_description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    triggered_order_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("orders.id", name="fk_referrals_triggered_order_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    promo_code_generated: Mapped[str | None] = mapped_column(String(50), nullable=True)


class WalletTransaction(Base, TimestampMixin):
    """Écriture comptable du portefeuille client interne (non retirable en espèces)."""

    __tablename__ = "wallet_transactions"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_wallet_transactions_amount_positive"),
        CheckConstraint("balance_after >= 0", name="ck_wallet_transactions_balance_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    customer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.id", name="fk_wallet_transactions_customer_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("orders.id", name="fk_wallet_transactions_order_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    transaction_type: Mapped[WalletTransactionType] = mapped_column(
        Enum(WalletTransactionType, native_enum=False),
        nullable=False,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    balance_after: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    description: Mapped[str] = mapped_column(String(255), nullable=False)

