"""Schémas Pydantic du module paiements, acomptes, soldes et Mobile Money."""

from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.security import normalize_phone
from app.modules.payments.models import PaymentMethod, PaymentStatus


class PaymentCreate(BaseModel):
    """Données d'enregistrement manuel d'un paiement par le personnel."""

    order_id: int
    amount: Decimal = Field(gt=0)
    method: PaymentMethod
    status: PaymentStatus = PaymentStatus.CONFIRMED
    external_reference: str | None = None


class PaymentUpdate(BaseModel):
    """Mise à jour du statut ou de la référence externe d'un paiement."""

    status: PaymentStatus
    external_reference: str | None = None


class PaymentOut(BaseModel):
    """Représentation complète d'un paiement enregistré (usage interne staff)."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    reference: str
    order_id: int
    amount: Decimal
    method: PaymentMethod
    status: PaymentStatus
    external_reference: str | None
    provider_name: str | None = None
    provider_transaction_id: str | None = None
    checkout_url: str | None = None
    provider_error: str | None = None
    paid_at: datetime


class PaymentPublicOut(BaseModel):
    """Représentation publique d'un paiement sans diagnostics internes fournisseur."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    reference: str
    order_id: int
    amount: Decimal
    method: PaymentMethod
    status: PaymentStatus
    external_reference: str | None
    provider_name: str | None = None
    provider_transaction_id: str | None = None
    checkout_url: str | None = None
    paid_at: datetime


class MobileMoneyInitiateRequest(BaseModel):
    """Demande d'initiation d'un paiement Mobile Money auprès d'un opérateur/agrégateur."""

    order_id: int
    amount: Decimal | None = Field(default=None, gt=0)
    phone_number: str = Field(min_length=6, max_length=30)
    idempotency_key: str | None = Field(default=None, min_length=6, max_length=120)
    guest_token: str | None = Field(default=None, max_length=100)

    @field_validator("phone_number")
    @classmethod
    def clean_phone(cls, value: str) -> str:
        return normalize_phone(value)


class MobileMoneyProviderStatusOut(BaseModel):
    """État opérationnel de l'adaptateur Mobile Money (sans secrets)."""

    enabled: bool
    configured: bool
    provider: str
    currency: str
    mode: str


class MobileMoneyWebhookAckOut(BaseModel):
    """Accusé de réception d'un webhook opérateur Mobile Money."""

    status: str
    processed: bool
    idempotent_replay: bool = False
    payment_id: int | None = None
    payment_status: str | None = None
    order_balance_due: Decimal | None = None
