"""Schémas Pydantic du module livraisons, portail livreur et suivi GPS."""

from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict

from app.modules.deliveries.models import DeliveryStatus

class DeliveryOut(BaseModel):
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
    courier_id: int | None = None
    courier_name: str | None = None
    status: DeliveryStatus | None = None
    scheduled_at: datetime | None = None


