"""Schémas Pydantic du module commandes multicanales et commandes invité."""

from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.security import validate_e164_phone, validate_safe_image_url

from app.modules.deliveries.schemas import DeliveryOut
from app.modules.orders.models import OrderChannel, OrderStatus, ReceptionMode
from app.modules.payments.schemas import PaymentOut, PaymentPublicOut

class OrderItemCreate(BaseModel):
    """Ligne de commande soumise lors de la création (produit catalogue ou sur mesure)."""

    product_id: int | None = None
    custom_product_name: str | None = Field(default=None, max_length=160)
    custom_specifications: str | None = Field(default=None, max_length=1000)
    quantity: int = Field(default=1, ge=1, le=500)
    option_ids: list[int] = Field(default_factory=list, max_length=20)
    custom_message: str | None = Field(default=None, max_length=255)
    reference_image_url: str | None = Field(default=None, max_length=500)

    @field_validator("custom_product_name", "custom_specifications", "custom_message")
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        """Nettoie les espaces superflus des champs texte optionnels."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("reference_image_url")
    @classmethod
    def check_reference_image_url(cls, value: str | None) -> str | None:
        """Valide que l'URL d'image de référence utilise un schéma sûr."""
        return validate_safe_image_url(value)


class DeliveryInput(BaseModel):
    """Informations de livraison et coordonnées GPS associées à une commande."""

    recipient_name: str = Field(min_length=2, max_length=150)
    recipient_phone: str = Field(min_length=6, max_length=30)
    address: str = Field(min_length=3, max_length=255)
    zone_id: int | None = None
    zone: str | None = Field(default=None, max_length=100)
    destination_latitude: float | None = Field(default=None, ge=-90.0, le=90.0)
    destination_longitude: float | None = Field(default=None, ge=-180.0, le=180.0)
    instructions: str | None = Field(default=None, max_length=1000)
    fee: Decimal = Field(default=Decimal("0.00"), ge=0, le=Decimal("1000000.00"))
    scheduled_at: datetime | None = None

    @field_validator("recipient_name")
    @classmethod
    def clean_recipient_name(cls, value: str) -> str:
        """Nettoie et vérifie la présence d'un nom de destinataire non vide."""
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Le nom du destinataire doit contenir au moins 2 caractères")
        return cleaned

    @field_validator("recipient_phone")
    @classmethod
    def clean_recipient_phone(cls, value: str) -> str:
        """Normalise et valide le numéro du destinataire au format E.164."""
        return validate_e164_phone(value)

    @field_validator("address")
    @classmethod
    def clean_address(cls, value: str) -> str:
        """Nettoie et vérifie que l'adresse de livraison n'est pas vide."""
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("L'adresse de livraison doit contenir au moins 3 caractères")
        return cleaned

    @field_validator("zone", "instructions")
    @classmethod
    def strip_optional_delivery_text(cls, value: str | None) -> str | None:
        """Nettoie les espaces superflus des champs texte optionnels de livraison."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class OrderCreate(BaseModel):
    """Données de création d'une commande authentifiée (client web ou saisie personnel)."""

    customer_id: int | None = None  # Obligatoire pour saisie staff; déduit du token pour client
    channel: OrderChannel = OrderChannel.WEB
    reception_mode: ReceptionMode = ReceptionMode.PICKUP
    requested_datetime: datetime | None = None
    requested_slot: str | None = Field(default=None, max_length=80)
    special_instructions: str | None = Field(default=None, max_length=2000)
    promotion_code: str | None = Field(default=None, max_length=60)
    promotion_link_token: str | None = Field(default=None, max_length=100)
    session_id: str | None = Field(default=None, max_length=100)
    use_wallet_credit: bool = False
    items: list[OrderItemCreate] = Field(min_length=1, max_length=50)
    delivery: DeliveryInput | None = None


class GuestOrderCreate(BaseModel):
    """Données de création d'une commande invité sans création de compte préalable."""

    guest_first_name: str = Field(min_length=2, max_length=100)
    guest_last_name: str = Field(min_length=2, max_length=100)
    guest_phone: str = Field(min_length=6, max_length=30)
    guest_email: EmailStr | None = None
    reception_mode: ReceptionMode = ReceptionMode.PICKUP
    requested_datetime: datetime | None = None
    requested_slot: str | None = Field(default=None, max_length=80)
    special_instructions: str | None = Field(default=None, max_length=2000)
    promotion_code: str | None = Field(default=None, max_length=60)
    promotion_link_token: str | None = Field(default=None, max_length=100)
    session_id: str | None = Field(default=None, max_length=100)
    items: list[OrderItemCreate] = Field(min_length=1, max_length=50)
    delivery: DeliveryInput | None = None

    @field_validator("guest_first_name", "guest_last_name")
    @classmethod
    def clean_guest_names(cls, value: str) -> str:
        """Nettoie et garantit que prénom et nom invité contiennent au moins 2 caractères utiles."""
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Le nom et le prénom doivent contenir au moins 2 caractères")
        return cleaned

    @field_validator("guest_phone")
    @classmethod
    def clean_guest_phone(cls, value: str) -> str:
        """Normalise et valide le numéro de téléphone invité au format E.164 strict."""
        return validate_e164_phone(value)


class OrderStatusUpdate(BaseModel):
    """Demande de transition de statut d'une commande par le personnel."""

    status: OrderStatus
    auto_deduct_stock: bool = False
    restock_on_cancel: bool = False


class CustomItemQuoteInput(BaseModel):
    """Tarification unitaire d'une ligne de commande sur mesure avant production."""

    order_item_id: int = Field(gt=0)
    unit_price: Decimal = Field(ge=0, le=Decimal("10000000.00"))
    unit_cost_snapshot: Decimal | None = Field(default=None, ge=0, le=Decimal("10000000.00"))
    options_summary: str | None = Field(default=None, max_length=1000)

    @field_validator("options_summary")
    @classmethod
    def clean_options_summary(cls, value: str | None) -> str | None:
        """Nettoie les espaces superflus du résumé des spécifications sur mesure."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class OrderQuoteUpdate(BaseModel):
    """Demande de chiffrage des lignes sur mesure d'une commande en attente."""

    items: list[CustomItemQuoteInput] = Field(min_length=1, max_length=50)


class OrderItemPublicOut(BaseModel):
    """Ligne de commande exposée au client ou visiteur sans coût interne de fabrication."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    product_id: int | None
    product_name: str
    quantity: int
    unit_price: Decimal
    options_summary: str | None
    custom_message: str | None
    reference_image_url: str | None = None
    line_total: Decimal


class OrderItemOut(OrderItemPublicOut):
    """Ligne de commande complète (usage interne staff) incluant le coût unitaire."""

    unit_cost_snapshot: Decimal


class OrderCustomerOut(BaseModel):
    """Vue commande destinée au client ou invité sans coûts internes ni erreurs brutes fournisseur."""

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
    items: list[OrderItemPublicOut] = []
    payments: list[PaymentPublicOut] = []
    delivery: DeliveryOut | None = None
    is_guest_order: bool = False
    created_at: datetime


class OrderOut(BaseModel):
    """Vue commande complète destinée au personnel autorisé."""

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


class GuestOrderOut(OrderCustomerOut):
    """Représentation retournée à la création d'une commande invité incluant le jeton de suivi."""

    guest_access_token: str | None = None


class GuestOrderReadOut(OrderCustomerOut):
    """Représentation de consultation d'une commande invité sans réexposition du jeton d'accès."""

