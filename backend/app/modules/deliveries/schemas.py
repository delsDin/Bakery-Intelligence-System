"""Schémas Pydantic du module livraisons, portail livreur et suivi GPS."""

from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.deliveries.models import DeliveryStatus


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
