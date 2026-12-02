from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.delivery import DeliveryStatus
from app.models.order import OrderChannel, OrderStatus, ReceptionMode
from app.models.payment import PaymentMethod, PaymentStatus


class OrderItemCreate(BaseModel):
    product_id: int
    quantity: int = Field(default=1, ge=1)
    option_ids: list[int] = []
    custom_message: str | None = None


class DeliveryInput(BaseModel):
    recipient_name: str
    recipient_phone: str
    address: str
    zone_id: int | None = None
    zone: str | None = None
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


class OrderStatusUpdate(BaseModel):
    status: OrderStatus
    auto_deduct_stock: bool = False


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
    line_total: Decimal


class PaymentCreate(BaseModel):
    order_id: int
    amount: Decimal = Field(gt=0)
    method: PaymentMethod
    status: PaymentStatus = PaymentStatus.CONFIRMED
    external_reference: str | None = None


class PaymentUpdate(BaseModel):
    status: PaymentStatus
    external_reference: str | None = None


class PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    reference: str
    order_id: int
    amount: Decimal
    method: PaymentMethod
    status: PaymentStatus
    external_reference: str | None
    paid_at: datetime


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

