"""Schémas Pydantic du module livraisons, zones tarifaires, livreurs et suivi GPS."""

from datetime import datetime
from decimal import Decimal
import math

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.security import validate_e164_phone, validate_safe_image_url
from app.modules.deliveries.models import DeliveryStatus

MAX_DELIVERY_FEE = Decimal("1000000.00")
MAX_ESTIMATED_MINUTES = 10_080


class DeliveryZoneCreate(BaseModel):
    """Données de création d'une zone de livraison tarifée."""

    name: str = Field(min_length=2, max_length=120)
    fee: Decimal = Field(ge=0, le=MAX_DELIVERY_FEE)
    estimated_minutes: int = Field(default=45, ge=0, le=MAX_ESTIMATED_MINUTES)
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        """Nettoie le nom de zone et vérifie qu'il comporte au moins 2 caractères utiles."""
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Le nom de la zone doit contenir au moins 2 caractères")
        return cleaned


class DeliveryZoneUpdate(BaseModel):
    """Données de mise à jour partielle d'une zone de livraison."""

    name: str | None = Field(default=None, max_length=120)
    fee: Decimal | None = Field(default=None, ge=0, le=MAX_DELIVERY_FEE)
    estimated_minutes: int | None = Field(default=None, ge=0, le=MAX_ESTIMATED_MINUTES)
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        """Nettoie le nom de zone lorsqu'il est fourni et rejette les valeurs vides."""
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Le nom de la zone doit contenir au moins 2 caractères")
        return cleaned

    @model_validator(mode="after")
    def reject_explicit_nulls(self) -> "DeliveryZoneUpdate":
        """Rejette les valeurs null explicites sur les champs obligatoires d'une zone."""
        for field_name in ("name", "fee", "estimated_minutes", "is_active"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"Le champ '{field_name}' ne peut pas être null")
        return self


class DeliveryZoneOut(BaseModel):
    """Représentation d'une zone de livraison tarifée."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    fee: Decimal
    estimated_minutes: int
    is_active: bool


class CourierCreate(BaseModel):
    """Données de création d'un livreur avec liaison optionnelle à un compte utilisateur."""

    user_id: int | None = Field(default=None, gt=0)
    full_name: str = Field(min_length=2, max_length=150)
    phone: str = Field(min_length=6, max_length=30)
    vehicle_type: str | None = Field(default=None, max_length=60)
    is_active: bool = True

    @field_validator("full_name")
    @classmethod
    def clean_full_name(cls, value: str) -> str:
        """Nettoie le nom complet du livreur et vérifie au moins 2 caractères utiles."""
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Le nom complet du livreur doit contenir au moins 2 caractères")
        return cleaned

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str) -> str:
        """Valide et normalise le numéro de téléphone du livreur au format E.164."""
        return validate_e164_phone(value)

    @field_validator("vehicle_type")
    @classmethod
    def clean_vehicle_type(cls, value: str | None) -> str | None:
        """Nettoie le type de véhicule optionnel."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class CourierUpdate(BaseModel):
    """Données de mise à jour partielle d'un livreur."""

    user_id: int | None = Field(default=None, gt=0)
    full_name: str | None = Field(default=None, max_length=150)
    phone: str | None = Field(default=None, max_length=30)
    vehicle_type: str | None = Field(default=None, max_length=60)
    is_active: bool | None = None

    @field_validator("full_name")
    @classmethod
    def clean_full_name(cls, value: str | None) -> str | None:
        """Nettoie le nom complet lorsqu'il est renseigné et rejette les valeurs vides."""
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Le nom complet du livreur doit contenir au moins 2 caractères")
        return cleaned

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str | None) -> str | None:
        """Valide et normalise le numéro de téléphone lorsqu'il est renseigné."""
        if value is None:
            return None
        return validate_e164_phone(value)

    @field_validator("vehicle_type")
    @classmethod
    def clean_vehicle_type(cls, value: str | None) -> str | None:
        """Nettoie le type de véhicule optionnel."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def reject_explicit_nulls(self) -> "CourierUpdate":
        """Rejette les valeurs null explicites sur les champs obligatoires d'un livreur."""
        for field_name in ("full_name", "phone", "is_active"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"Le champ '{field_name}' ne peut pas être null")
        return self


class CourierOut(BaseModel):
    """Représentation d'un livreur enregistré."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    user_id: int | None = None
    full_name: str
    phone: str
    vehicle_type: str | None = None
    is_active: bool


class DeliveryOut(BaseModel):
    """Représentation complète d'une livraison pour le back-office et le client propriétaire."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    order_id: int
    zone_id: int | None
    courier_id: int | None
    recipient_name: str
    recipient_phone: str
    address: str
    zone: str | None
    destination_latitude: float | None = None
    destination_longitude: float | None = None
    instructions: str | None
    fee: Decimal
    scheduled_at: datetime | None
    courier_name: str | None
    status: DeliveryStatus
    delivery_pin: str | None = None
    last_latitude: float | None = None
    last_longitude: float | None = None
    last_location_at: datetime | None = None
    confirmed_at: datetime | None = None
    proof_image_url: str | None = None


class CourierDeliveryOut(BaseModel):
    """Vue livraison destinée au portail livreur sans exposition du code PIN client."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    order_id: int
    zone_id: int | None
    courier_id: int | None
    recipient_name: str
    recipient_phone: str
    address: str
    zone: str | None
    destination_latitude: float | None = None
    destination_longitude: float | None = None
    instructions: str | None
    fee: Decimal
    scheduled_at: datetime | None
    courier_name: str | None
    status: DeliveryStatus
    last_latitude: float | None = None
    last_longitude: float | None = None
    last_location_at: datetime | None = None
    confirmed_at: datetime | None = None
    proof_image_url: str | None = None


class DeliveryUpdate(BaseModel):
    """Données de mise à jour partielle et d'affectation livreur d'une livraison."""

    courier_id: int | None = Field(default=None, gt=0)
    courier_name: str | None = Field(default=None, max_length=120)
    status: DeliveryStatus | None = None
    scheduled_at: datetime | None = None

    @field_validator("courier_name")
    @classmethod
    def clean_courier_name(cls, value: str | None) -> str | None:
        """Nettoie le nom du livreur optionnel et convertit une chaîne blanche en None."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def reject_explicit_null_status(self) -> "DeliveryUpdate":
        """Rejette une valeur null explicite sur le champ non nullable status."""
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("Le champ 'status' ne peut pas être null")
        return self


class LocationUpdateRequest(BaseModel):
    """Coordonnées GPS transmises par l'appareil du livreur en cours de tournée."""

    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)

    @field_validator("latitude", "longitude")
    @classmethod
    def check_finite(cls, value: float) -> float:
        """Rejette toute coordonnée GPS non finie (NaN ou infini)."""
        if not math.isfinite(value):
            raise ValueError("Les coordonnées GPS doivent être des nombres finis")
        return value


class DeliveryConfirmRequest(BaseModel):
    """Confirmation de remise au client par code PIN et preuve photo optionnelle."""

    pin: str = Field(min_length=4, max_length=10)
    proof_image_url: str | None = Field(default=None, max_length=500)

    @field_validator("proof_image_url")
    @classmethod
    def check_proof_image_url(cls, value: str | None) -> str | None:
        """Valide que l'URL de preuve photo utilise un schéma sûr."""
        return validate_safe_image_url(value)


class DeliveryFailRequest(BaseModel):
    """Déclaration d'un échec de livraison par le livreur assigné avec motif obligatoire."""

    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        """Nettoie le motif d'échec et vérifie qu'il comporte au moins 3 caractères utiles."""
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Le motif d'échec doit contenir au moins 3 caractères")
        return cleaned


class TrackingSnapshotOut(BaseModel):
    """Instantané unifié (REST et WebSocket) de statut et de position GPS d'une livraison."""

    event: str
    delivery_id: int
    order_id: int
    status: str
    courier_name: str | None = None
    zone: str | None = None
    destination_latitude: float | None = None
    destination_longitude: float | None = None
    latitude: float | None = None
    longitude: float | None = None
    last_location_at: str | None = None
    confirmed_at: str | None = None
    proof_image_url: str | None = None
