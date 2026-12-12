"""Modèles SQLAlchemy de notifications multi-canaux (In-App, Email, SMS, WhatsApp)."""

import enum

from sqlalchemy import Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class NotificationChannel(str, enum.Enum):
    """Canal d'acheminement d'une notification client."""

    IN_APP = "in_app"
    EMAIL = "email"
    WHATSAPP = "whatsapp"
    SMS = "sms"


class NotificationStatus(str, enum.Enum):
    """Statut opérationnel du cycle de vie d'une notification."""

    ENVOYE = "envoye"
    ECHEC = "echec"
    SIMULE = "simule"
    EN_COURS = "en_cours"
    LIVRE = "livre"
    LU = "lu"


class Notification(Base, TimestampMixin):
    """Historique d'envoi et de suivi de délivrabilité d'une notification."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    customer_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("customers.id", ondelete="CASCADE"), nullable=True, index=True
    )
    order_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    channel: Mapped[NotificationChannel] = mapped_column(
        Enum(NotificationChannel, native_enum=False), default=NotificationChannel.IN_APP, nullable=False
    )
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default=NotificationStatus.ENVOYE.value, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    external_message_id: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True, index=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)

