"""Schémas Pydantic du module clients, carnet d'adresses et notifications."""

from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.security import normalize_phone
from app.modules.customers.models import NotificationChannel

class CustomerAddressCreate(BaseModel):
    """Données de création d'une adresse de livraison client."""

    label: str = "Domicile"
    street: str
    district: str | None = None
    city: str
    instructions: str | None = None
    is_default: bool = False


class CustomerAddressOut(CustomerAddressCreate):
    """Représentation d'une adresse client enregistrée."""

    model_config = ConfigDict(from_attributes=True)
    id: int


class CustomerCreate(BaseModel):
    """Données de création d'une fiche client par le personnel."""

    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=6, max_length=30)
    email: EmailStr | None = None
    preferences: str | None = None
    notes: str | None = None

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str) -> str:
        """Normalise le numéro de téléphone lors de la saisie manuelle."""
        return normalize_phone(value)


class CustomerUpdate(BaseModel):
    """Données de mise à jour d'une fiche client par le personnel."""

    first_name: str | None = None
    last_name: str | None = None
    email: EmailStr | None = None
    preferences: str | None = None
    notes: str | None = None
    is_active: bool | None = None


class CustomerSelfUpdate(BaseModel):
    """Données de mise à jour de son propre profil par un client."""

    first_name: str | None = None
    last_name: str | None = None
    email: EmailStr | None = None
    preferences: str | None = None


class CustomerSelfOut(BaseModel):
    """Représentation du profil client destinée au client lui-même (sans notes internes staff)."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    first_name: str
    last_name: str
    phone: str
    email: EmailStr | None
    preferences: str | None
    phone_verified_at: datetime | None = None
    referral_code: str | None = None
    wallet_balance: Decimal = Decimal("0.00")
    is_active: bool
    addresses: list[CustomerAddressOut] = []
    created_at: datetime


class CustomerOut(CustomerSelfOut):
    """Représentation complète d'un client destinée au personnel (inclut les notes internes)."""

    notes: str | None = None


class CustomerDetailOut(CustomerOut):
    """Fiche client enrichie avec ses indicateurs d'achat."""

    orders_count: int = 0
    total_spent: float = 0.0
    last_order_at: datetime | None = None


class NotificationCreate(BaseModel):
    customer_id: int | None = None
    order_id: int | None = None
    channel: NotificationChannel = NotificationChannel.IN_APP
    title: str
    message: str


class NotificationOut(NotificationCreate):
    model_config = ConfigDict(from_attributes=True)
    id: int
    status: str
    external_message_id: str | None = None
    error_detail: str | None = None
    created_at: datetime
