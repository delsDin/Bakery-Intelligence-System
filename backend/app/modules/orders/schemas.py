"""Schémas Pydantic du module commandes multicanales et commandes invité."""

from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.security import validate_e164_phone

from app.modules.deliveries.schemas import DeliveryOut
from app.modules.orders.models import OrderChannel, OrderStatus, ReceptionMode
from app.modules.payments.schemas import PaymentOut

class OrderItemCreate(BaseModel):
    product_id: int | None = None
    custom_product_name: str | None = Field(default=None, max_length=160)
    custom_specifications: str | None = Field(default=None, max_length=1000)
    quantity: int = Field(default=1, ge=1)
    option_ids: list[int] = []
    custom_message: str | None = None
    reference_image_url: str | None = Field(default=None, max_length=500)


class DeliveryInput(BaseModel):
    recipient_name: str
    recipient_phone: str
    address: str
    zone_id: int | None = None
    zone: str | None = None
    destination_latitude: float | None = None
    destination_longitude: float | None = None
    instructions: str | None = None
    fee: Decimal = Field(default=Decimal("0.00"), ge=0)
    scheduled_at: datetime | None = None


class OrderCreate(BaseModel):
    customer_id: int | None = None  # Obligatoire pour saisie staff; déduit du token pour client
    channel: OrderChannel = OrderChannel.WEB
    reception_mode: ReceptionMode = ReceptionMode.PICKUP
    requested_datetime: datetime | None = None
    requested_slot: str | None = None
    special_instructions: str | None = None
    promotion_code: str | None = None
    promotion_link_token: str | None = None
    session_id: str | None = Field(default=None, max_length=100)
    use_wallet_credit: bool = False
    items: list[OrderItemCreate] = Field(min_length=1)
    delivery: DeliveryInput | None = None


class GuestOrderCreate(BaseModel):
    """Données de création d'une commande invité sans création de compte préalable."""

    guest_first_name: str = Field(min_length=2, max_length=100)
    guest_last_name: str = Field(min_length=2, max_length=100)
    guest_phone: str = Field(min_length=6, max_length=30)
    guest_email: EmailStr | None = None
    reception_mode: ReceptionMode = ReceptionMode.PICKUP
    requested_datetime: datetime | None = None
    requested_slot: str | None = None
    special_instructions: str | None = None
    promotion_code: str | None = None
    promotion_link_token: str | None = None
    session_id: str | None = Field(default=None, max_length=100)
    items: list[OrderItemCreate] = Field(min_length=1)
    delivery: DeliveryInput | None = None

    @field_validator("guest_phone")
    @classmethod
    def clean_guest_phone(cls, value: str) -> str:
        """Normalise et valide le numéro de téléphone invité au format E.164 strict."""
        return validate_e164_phone(value)


class OrderStatusUpdate(BaseModel):
    status: OrderStatus
    auto_deduct_stock: bool = False
    restock_on_cancel: bool = False


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    product_id: int | None
    product_name: str
    quantity: int
    unit_price: Decimal
    unit_cost_snapshot: Decimal
    options_summary: str | None
    custom_message: str | None
    reference_image_url: str | None = None
    line_total: Decimal



class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    reference: str
    customer_id: int
    channel: OrderChannel
    status: OrderStatus
    reception_mode: ReceptionMode
    requested_datetime: datetime | None
    requested_slot: str | None
    special_instructions: str | None
    subtotal_amount: Decimal
    discount_amount: Decimal
    delivery_fee: Decimal
    wallet_credit_used: Decimal = Decimal("0.00")
    total_amount: Decimal
    paid_amount: Decimal
    balance_due: Decimal
    items: list[OrderItemOut] = []
    payments: list[PaymentOut] = []
    delivery: DeliveryOut | None = None
    is_guest_order: bool = False
    created_at: datetime


class GuestOrderOut(OrderOut):
    """Représentation d'une commande invité incluant le jeton de suivi sécurisé."""

    guest_access_token: str | None = None

