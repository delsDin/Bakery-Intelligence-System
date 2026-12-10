"""Schémas Pydantic du module clients, carnet d'adresses et notifications."""

from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.core.security import validate_e164_phone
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

    label: str = Field(default="Domicile", min_length=1, max_length=100)
    street: str = Field(min_length=1, max_length=255)
    district: str | None = Field(default=None, max_length=120)
    city: str = Field(min_length=1, max_length=100)
    instructions: str | None = Field(default=None, max_length=1000)
    latitude: float | None = Field(default=None, ge=-90.0, le=90.0)
    longitude: float | None = Field(default=None, ge=-180.0, le=180.0)
    is_default: bool = False

    @field_validator("label", "street", "city")
    @classmethod
    def clean_required_fields(cls, value: str) -> str:
        """Nettoie les espaces et rejette les champs d'adresse obligatoires vides."""
        return _strip_non_empty(value, min_len=1)

    @field_validator("district", "instructions")
    @classmethod
    def clean_optional_text(cls, value: str | None) -> str | None:
        """Normalise les champs texte optionnels en supprimant les espaces superflus."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned if cleaned else None


class CustomerAddressUpdate(BaseModel):
    """Données de mise à jour partielle d'une adresse client."""

    label: str | None = Field(default=None, min_length=1, max_length=100)
    street: str | None = Field(default=None, min_length=1, max_length=255)
    district: str | None = Field(default=None, max_length=120)
    city: str | None = Field(default=None, min_length=1, max_length=100)
    instructions: str | None = Field(default=None, max_length=1000)
    latitude: float | None = Field(default=None, ge=-90.0, le=90.0)
    longitude: float | None = Field(default=None, ge=-180.0, le=180.0)
    is_default: bool | None = None

    @field_validator("label", "street", "city")
    @classmethod
    def clean_required_fields(cls, value: str | None) -> str | None:
        """Nettoie les espaces sur les champs d'adresse modifiés."""
        return _strip_non_empty(value, min_len=1) if value is not None else None

    @field_validator("district", "instructions")
    @classmethod
    def clean_optional_text(cls, value: str | None) -> str | None:
        """Normalise les champs texte optionnels d'une adresse modifiée."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned if cleaned else None

    @model_validator(mode="after")
    def check_no_explicit_nulls(self) -> "CustomerAddressUpdate":
        """Rejette les null explicites sur les champs d'adresse non nullables."""
        _reject_explicit_nulls(self, ("label", "street", "city", "is_default"))
        return self


class CustomerAddressOut(BaseModel):
    """Représentation d'une adresse client enregistrée (découplée des validateurs d'entrée)."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    label: str
    street: str
    district: str | None = None
    city: str
    instructions: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    is_default: bool = False


class CustomerCreate(BaseModel):
    """Données de création d'une fiche client par le personnel."""

    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=6, max_length=30)
    email: EmailStr | None = None
    preferences: str | None = Field(default=None, max_length=4000)
    preferred_channel: NotificationChannel | None = None
    marketing_opt_in: bool = False
    whatsapp_opt_in: bool = True
    notes: str | None = Field(default=None, max_length=4000)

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
        """Normalise et valide le numéro de téléphone au format E.164 strict."""
        return validate_e164_phone(value)


class CustomerUpdate(BaseModel):
    """Données de mise à jour d'une fiche client par le personnel."""

    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    last_name: str | None = Field(default=None, min_length=1, max_length=100)
    email: EmailStr | None = None
    preferences: str | None = Field(default=None, max_length=4000)
    preferred_channel: NotificationChannel | None = None
    marketing_opt_in: bool | None = None
    whatsapp_opt_in: bool | None = None
    notes: str | None = Field(default=None, max_length=4000)
    is_active: bool | None = None

    @field_validator("first_name", "last_name")
    @classmethod
    def clean_names(cls, value: str | None) -> str | None:
        """Nettoie les espaces et rejette un nom ou prénom vide lors d'une mise à jour staff."""
        return _strip_non_empty(value, min_len=1) if value is not None else None

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: EmailStr | None) -> str | None:
        """Normalise l'adresse e-mail en minuscules."""
        return str(value).strip().lower() if value is not None else None

    @model_validator(mode="after")
    def check_no_explicit_nulls(self) -> "CustomerUpdate":
        """Rejette les null explicites sur les champs non nullables de CustomerUpdate."""
        _reject_explicit_nulls(self, ("first_name", "last_name", "is_active", "marketing_opt_in", "whatsapp_opt_in"))
        return self


class CustomerSelfUpdate(BaseModel):
    """Données de mise à jour de son propre profil par un client."""

    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    last_name: str | None = Field(default=None, min_length=1, max_length=100)
    email: EmailStr | None = None
    preferences: str | None = Field(default=None, max_length=500)
    preferred_channel: NotificationChannel | None = None
    marketing_opt_in: bool | None = None
    whatsapp_opt_in: bool | None = None

    @field_validator("first_name", "last_name")
    @classmethod
    def clean_names(cls, value: str | None) -> str | None:
        """Nettoie les espaces et rejette un nom ou prénom vide lors d'une mise à jour client."""
        return _strip_non_empty(value, min_len=1) if value is not None else None

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: EmailStr | None) -> str | None:
        """Normalise l'adresse e-mail client en minuscules."""
        return str(value).strip().lower() if value is not None else None

    @field_validator("preferences")
    @classmethod
    def clean_preferences(cls, value: str | None) -> str | None:
        """Nettoie le texte de préférence client et bloque toute injection JSON brute."""
        if value is None:
            return None
        cleaned = " ".join(value.strip().split())
        if not cleaned:
            return None
        if cleaned.startswith(("{", "[")):
            raise ValueError("Les préférences client doivent être saisies en texte simple (pas de JSON brut).")
        return cleaned

    @model_validator(mode="after")
    def check_no_explicit_nulls(self) -> "CustomerSelfUpdate":
        """Rejette les null explicites sur les champs non nullables de CustomerSelfUpdate."""
        _reject_explicit_nulls(self, ("first_name", "last_name", "marketing_opt_in", "whatsapp_opt_in"))
        return self


class CustomerSelfOut(BaseModel):
    """Représentation du profil client destinée au client lui-même (sans notes internes staff)."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    first_name: str
    last_name: str
    phone: str
    email: str | None = None
    preferences: str | None
    preferred_channel: str | None = None
    marketing_opt_in: bool = False
    whatsapp_opt_in: bool = True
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
    total_spent: Decimal = Decimal("0.00")
    last_order_at: datetime | None = None


class NotificationCreate(BaseModel):
    """Données d'envoi manuel d'une notification depuis le back-office."""

    customer_id: int | None = None
    order_id: int | None = None
    channel: NotificationChannel = NotificationChannel.IN_APP
    title: str = Field(min_length=1, max_length=160)
    message: str = Field(min_length=1, max_length=4000)

    @field_validator("title", "message")
    @classmethod
    def clean_text(cls, value: str) -> str:
        """Nettoie les espaces et rejette les titres ou messages de notification vides."""
        return _strip_non_empty(value, min_len=1)


class NotificationOut(BaseModel):
    """Représentation en lecture d'une notification enregistrée."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    customer_id: int | None = None
    order_id: int | None = None
    channel: NotificationChannel
    title: str
    message: str
    status: str
    retry_count: int = 0
    external_message_id: str | None = None
    error_detail: str | None = None
    created_at: datetime
