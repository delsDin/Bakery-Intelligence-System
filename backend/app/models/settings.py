"""Modèle SQLAlchemy des paramètres globaux de l'atelier pâtissier.

Ce module définit la table singleton shop_settings permettant de configurer
depuis le back-office les informations publiques, horaires, délais, créneaux,
moyens de paiement actifs et règles du programme de fidélité.
"""

from sqlalchemy import Boolean, CheckConstraint, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class ShopSettings(Base, TimestampMixin):
    """Configuration modifiable de l'atelier et du site vitrine."""

    __tablename__ = "shop_settings"
    __table_args__ = (
        CheckConstraint("min_order_hours >= 0", name="ck_shop_settings_min_order_hours_non_negative"),
        CheckConstraint("loyalty_orders_threshold >= 1", name="ck_shop_settings_loyalty_threshold_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    shop_name: Mapped[str] = mapped_column(String(160), default="Atelier Pâtisserie", nullable=False)
    phone: Mapped[str | None] = mapped_column(String(30), nullable=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    opening_hours: Mapped[str | None] = mapped_column(String(255), default="Lun-Sam : 08h00 - 19h00", nullable=True)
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
    about_text: Mapped[str | None] = mapped_column(Text, nullable=True)

