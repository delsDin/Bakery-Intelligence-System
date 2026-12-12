"""Modèle SQLAlchemy des paramètres globaux de l'atelier pâtissier.

Ce module définit la table singleton shop_settings permettant de configurer
depuis le back-office les informations publiques, horaires, délais, créneaux,
moyens de paiement actifs et règles du programme de fidélité.
"""

from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class ShopSettings(Base, TimestampMixin):
    """Configuration modifiable de l'atelier, du site vitrine et du programme de parrainage."""

    __tablename__ = "shop_settings"
    __table_args__ = (
        CheckConstraint("min_order_hours >= 0", name="ck_shop_settings_min_order_hours_non_negative"),
        CheckConstraint("loyalty_orders_threshold >= 1", name="ck_shop_settings_loyalty_threshold_positive"),
        CheckConstraint("referral_reward_value >= 0", name="ck_shop_settings_referral_value_non_negative"),
        CheckConstraint("referral_min_order_amount >= 0", name="ck_shop_settings_referral_min_order_non_negative"),
        CheckConstraint(
            "whatsapp_llm_timeout_seconds >= 1 AND whatsapp_llm_timeout_seconds <= 30",
            name="ck_shop_settings_whatsapp_llm_timeout_range",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    shop_name: Mapped[str] = mapped_column(String(160), default="Atelier Pâtisserie", nullable=False)
    phone: Mapped[str | None] = mapped_column(String(30), nullable=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    opening_hours: Mapped[str | None] = mapped_column(String(255), default="Lun-Sam : 08h00 - 19h00", nullable=True)
    closed_weekdays: Mapped[str | None] = mapped_column(String(30), nullable=True)
    closed_dates: Mapped[str | None] = mapped_column(Text, nullable=True)
    min_order_hours: Mapped[int] = mapped_column(Integer, default=24, nullable=False)
    available_slots: Mapped[str | None] = mapped_column(
        String(255), default="09h-12h,12h-15h,15h-18h", nullable=True
    )
    accept_cash: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    accept_mobile_money: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    loyalty_orders_threshold: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    loyalty_reward_description: Mapped[str] = mapped_column(
        String(255), default="Un coffret de 6 cupcakes offert", nullable=False
    )
    referral_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1", nullable=False
    )
    referral_reward_type: Mapped[str] = mapped_column(
        String(30), default="wallet_credit", server_default="wallet_credit", nullable=False
    )
    referral_reward_value: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=Decimal("1000.00"), server_default="1000.00", nullable=False
    )
    referral_reward_label: Mapped[str] = mapped_column(
        String(255), default="Récompense de parrainage", server_default="Récompense de parrainage", nullable=False
    )
    referral_min_order_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=Decimal("5000.00"), server_default="5000.00", nullable=False
    )
    whatsapp_llm_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )
    whatsapp_rule_assistant_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )
    whatsapp_llm_primary_provider: Mapped[str] = mapped_column(
        String(30), default="gemini", server_default="gemini", nullable=False
    )
    whatsapp_llm_fallback_order: Mapped[str | None] = mapped_column(
        String(120),
        default="gemini,openai,anthropic,custom",
        server_default="gemini,openai,anthropic,custom",
        nullable=True,
    )
    whatsapp_llm_timeout_seconds: Mapped[int] = mapped_column(
        Integer, default=8, server_default="8", nullable=False
    )
    whatsapp_enforce_min_delay: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )
    about_text: Mapped[str | None] = mapped_column(Text, nullable=True)

