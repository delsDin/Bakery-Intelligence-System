"""Modèles SQLAlchemy pour les sessions conversationnelles et actions d'assistant.

Définit les tables assistant_sessions (panier conversationnel multi-étapes des
clients web ou WhatsApp) et assistant_pending_actions (propositions d'écriture
du personnel en attente de confirmation humaine explicite).
"""

from datetime import datetime
import enum

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, Text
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


class AssistantEscalationRecipient(Base, TimestampMixin):
    """Membre du personnel explicitement autorisé à recevoir les escalades WhatsApp et web."""

    __tablename__ = "assistant_escalation_recipients"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", name="fk_assistant_escalation_recipients_user_id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    notify_whatsapp: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1", nullable=False
    )
    notify_in_app: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1", nullable=False
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1", nullable=False
    )


class AssistantHumanHandoff(Base, TimestampMixin):
    """Prise en charge humaine active pendant laquelle le bot se tait (reprise auto après 10 h)."""

    __tablename__ = "assistant_human_handoffs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    customer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.id", name="fk_assistant_human_handoffs_customer_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    reason: Mapped[str] = mapped_column(String(120), nullable=False)
    last_customer_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), default="active", server_default="active", nullable=False, index=True
    )
    escalated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    auto_resume_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by_user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("users.id", name="fk_assistant_human_handoffs_resolved_by_user_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )


class WhatsAppInboundMessage(Base, TimestampMixin):
    """File d'entrée WhatsApp assurant déduplication immédiate wamid et agrégation multi-messages."""

    __tablename__ = "whatsapp_inbound_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    customer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.id", name="fk_whatsapp_inbound_messages_customer_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    external_message_id: Mapped[str | None] = mapped_column(
        String(120), unique=True, nullable=True, index=True
    )
    message_type: Mapped[str] = mapped_column(String(30), default="text", nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", nullable=False, index=True
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AssistantConversationMessage(Base, TimestampMixin):
    """Historique persistant des échanges client/personnel avec l'assistant (mémoire et suivi)."""

    __tablename__ = "assistant_conversation_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    customer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.id", name="fk_assistant_conversation_messages_customer_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    channel: Mapped[str] = mapped_column(String(30), default="whatsapp", nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)

