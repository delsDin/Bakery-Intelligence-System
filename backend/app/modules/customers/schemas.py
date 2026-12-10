"""Schémas Pydantic du module clients, carnet d'adresses et notifications."""

from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.core.security import normalize_phone
from app.modules.customers.models import NotificationChannel


def _strip_non_empty(value: str, *, min_len: int = 1) -> str:
    cleaned = value.strip()
    if len(cleaned) < min_len:
        raise ValueError(f"Ce champ doit contenir au moins {min_len} caractère(s) non vide(s).")
    return cleaned


def _reject_explicit_nulls(model: BaseModel, non_nullable_fields: tuple[str, ...]) -> None:
    for field_name in non_nullable_fields:
        if field_name in model.model_fields_set and getattr(model, field_name) is None:
            raise ValueError(f"Le champ '{field_name}' ne peut pas être null.")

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

    @field_validator("first_name", "last_name")
    @classmethod
    def clean_names(cls, value: str) -> str:
        """Supprime les espaces superflus et rejette les noms vides."""
        return _strip_non_empty(value, min_len=1)

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: EmailStr | None) -> str | None:
        """Normalise l'adresse e-mail en minuscules."""
        return str(value).strip().lower() if value is not None else None

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str) -> str:
        """Normalise le numéro de téléphone au format E.164."""
        return normalize_phone(value)


class CustomerUpdate(BaseModel):
    """Données de mise à jour d'une fiche client par le personnel."""

    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    last_name: str | None = Field(default=None, min_length=1, max_length=100)
    email: EmailStr | None = None
    preferences: str | None = None
    notes: str | None = None
    is_active: bool | None = None

    @field_validator("first_name", "last_name")
    @classmethod
    def clean_names(cls, value: str | None) -> str | None:
        return _strip_non_empty(value, min_len=1) if value is not None else None

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: EmailStr | None) -> str | None:
        return str(value).strip().lower() if value is not None else None

    @model_validator(mode="after")
    def check_no_explicit_nulls(self) -> "CustomerUpdate":
        _reject_explicit_nulls(self, ("first_name", "last_name", "is_active"))
        return self


class CustomerSelfUpdate(BaseModel):
    """Données de mise à jour de son propre profil par un client."""

    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    last_name: str | None = Field(default=None, min_length=1, max_length=100)
    email: EmailStr | None = None
    preferences: str | None = None

    @field_validator("first_name", "last_name")
    @classmethod
    def clean_names(cls, value: str | None) -> str | None:
        return _strip_non_empty(value, min_len=1) if value is not None else None

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: EmailStr | None) -> str | None:
        return str(value).strip().lower() if value is not None else None

    @model_validator(mode="after")
    def check_no_explicit_nulls(self) -> "CustomerSelfUpdate":
        _reject_explicit_nulls(self, ("first_name", "last_name"))
        return self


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
