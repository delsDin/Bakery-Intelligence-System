"""Modèles SQLAlchemy pour les sessions conversationnelles et actions d'assistant.

Définit les tables assistant_sessions (panier conversationnel multi-étapes des
clients web ou WhatsApp) et assistant_pending_actions (propositions d'écriture
du personnel en attente de confirmation humaine explicite).
"""

from datetime import datetime
import enum

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class PendingActionStatus(str, enum.Enum):
    """Statut d'une action proposée par l'assistant personnel."""

    PENDING = "en_attente"
    CONFIRMED = "confirmee"
    CANCELLED = "annulee"
    EXPIRED = "expiree"


class AssistantSession(Base, TimestampMixin):
    """Session conversationnelle de commande liée à un client (web ou WhatsApp)."""

    __tablename__ = "assistant_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    customer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.id", name="fk_assistant_sessions_customer_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    channel: Mapped[str] = mapped_column(String(20), default="web", nullable=False)
    state: Mapped[str] = mapped_column(String(40), default="idle", nullable=False, index=True)
    draft_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AssistantPendingAction(Base, TimestampMixin):
    """Action de création ou modification proposée par l'assistant interne avant validation."""

    __tablename__ = "assistant_pending_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", name="fk_assistant_pending_actions_user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    action_type: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    summary: Mapped[str] = mapped_column(String(255), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[PendingActionStatus] = mapped_column(
        Enum(PendingActionStatus, native_enum=False),
        default=PendingActionStatus.PENDING,
        nullable=False,
        index=True,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

