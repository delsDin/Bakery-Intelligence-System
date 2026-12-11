"""Schémas Pydantic du module promotions, coupons et liens de partage."""

from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.security import validate_safe_image_url
from app.modules.promotions.models import DiscountType

class PromotionCreate(BaseModel):
    name: str = Field(min_length=2, max_length=150)
    code: str | None = None
    share_token: str | None = Field(default=None, min_length=4, max_length=64)
    description: str | None = None
    image_url: str | None = None
    discount_type: DiscountType
    discount_value: Decimal = Field(gt=0)
    min_order_amount: Decimal = Field(default=Decimal("0.00"), ge=0)
    start_date: datetime
    end_date: datetime
    max_uses: int | None = Field(default=None, ge=1)
    is_active: bool = True
    is_public: bool = True
    product_ids: list[int] = Field(default_factory=list)

    @field_validator("image_url")
    @classmethod
    def check_image_url(cls, value: str | None) -> str | None:
        return validate_safe_image_url(value)

    @model_validator(mode="after")
    def validate_promotion_rules(self) -> "PromotionCreate":
        if self.end_date <= self.start_date:
            raise ValueError("La date de fin doit être postérieure à la date de début")
        if self.discount_type == DiscountType.PERCENTAGE and self.discount_value > Decimal("100"):
            raise ValueError("Une réduction en pourcentage ne peut pas dépasser 100 %")
        return self


class PromotionUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    image_url: str | None = None
    min_order_amount: Decimal | None = Field(default=None, ge=0)
    start_date: datetime | None = None
    end_date: datetime | None = None
    max_uses: int | None = Field(default=None, ge=1)
    is_active: bool | None = None
    is_public: bool | None = None
    product_ids: list[int] | None = None

    @field_validator("image_url")
    @classmethod
    def check_image_url(cls, value: str | None) -> str | None:
        return validate_safe_image_url(value)


class PromotionPublicOut(BaseModel):
    """Vue publique d'une offre promotionnelle active sans compteurs internes."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    code: str | None
    share_token: str | None = None
    description: str | None
    image_url: str | None = None
    discount_type: DiscountType
    discount_value: Decimal
    min_order_amount: Decimal
    start_date: datetime
    end_date: datetime
    eligible_product_ids: list[int] = Field(default_factory=list)


class PromotionOut(BaseModel):
    """Représentation complète back-office d'une campagne promotionnelle."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    code: str | None
    share_token: str | None = None
    description: str | None
    image_url: str | None = None
    discount_type: DiscountType
    discount_value: Decimal
    min_order_amount: Decimal
    start_date: datetime
    end_date: datetime
    max_uses: int | None
    current_uses: int
    is_active: bool
    is_public: bool = True
    eligible_product_ids: list[int] = Field(default_factory=list)


class PromotionLinkOut(BaseModel):
    """Détails publics d'une promotion résolue depuis un lien de partage ou un code."""

    id: int
    name: str
    code: str | None
    share_token: str | None
    description: str | None
    image_url: str | None = None
    discount_type: DiscountType
    discount_value: Decimal
    min_order_amount: Decimal
    start_date: datetime
    end_date: datetime
    eligible_product_ids: list[int] = Field(default_factory=list)
    share_path: str


class PromotionValidateItem(BaseModel):
    """Ligne de panier pour simuler l'application d'une promotion ou d'un lien promo."""

    product_id: int
    quantity: int = Field(default=1, ge=1)


class PromotionValidateRequest(BaseModel):
    """Demande publique de validation d'un coupon ou d'un lien de promotion."""

    promotion_code: str | None = None
    promotion_link_token: str | None = None
    items: list[PromotionValidateItem] = Field(min_length=1)


class PromotionValidateOut(BaseModel):
    """Résultat de validation et remise estimée d'une promotion sur un panier."""

    valid: bool
    promotion_id: int
    promotion_name: str
    promotion_code: str | None
    share_token: str | None
    subtotal_amount: Decimal
    discount_amount: Decimal
    total_after_discount: Decimal


class PromotionStatsOut(BaseModel):
    promotion_id: int
    name: str
    code: str | None
    orders_count: int
    total_sales: float
    total_discount_given: float
    estimated_gross_margin: float


