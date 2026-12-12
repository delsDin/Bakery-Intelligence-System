"""Schémas Pydantic du module promotions, coupons et liens de partage."""

from datetime import datetime, timezone
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.security import validate_safe_image_url
from app.modules.promotions.models import DiscountType

MAX_PROMOTION_AMOUNT = Decimal("10000000.00")
MAX_PROMOTION_USES = 1_000_000


def normalize_utc_datetime(dt: datetime) -> datetime:
    """Convertit un horodatage naïf ou localisé en horodatage UTC timezone-aware."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _deduplicate_positive_ids(values: list[int], field_label: str) -> list[int]:
    """Valide des identifiants strictement positifs et les déduplique en conservant l'ordre."""
    cleaned: list[int] = []
    seen: set[int] = set()
    for item_id in values:
        if item_id <= 0:
            raise ValueError(f"Chaque identifiant de {field_label} doit être un entier positif")
        if item_id not in seen:
            seen.add(item_id)
            cleaned.append(item_id)
    return cleaned


class PromotionCreate(BaseModel):
    """Données de création d'une campagne promotionnelle ou d'un code coupon."""

    name: str = Field(min_length=2, max_length=150)
    code: str | None = Field(default=None, max_length=50)
    share_token: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=2000)
    image_url: str | None = Field(default=None, max_length=500)
    discount_type: DiscountType
    discount_value: Decimal = Field(gt=0, le=MAX_PROMOTION_AMOUNT)
    min_order_amount: Decimal = Field(default=Decimal("0.00"), ge=0, le=MAX_PROMOTION_AMOUNT)
    start_date: datetime
    end_date: datetime
    max_uses: int | None = Field(default=None, ge=1, le=MAX_PROMOTION_USES)
    is_active: bool = True
    is_public: bool = True
    product_ids: list[int] = Field(default_factory=list, max_length=200)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        """Nettoie le nom et vérifie qu'il contient au moins 2 caractères utiles."""
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Le nom de la promotion doit contenir au moins 2 caractères")
        return cleaned

    @field_validator("code")
    @classmethod
    def clean_code(cls, value: str | None) -> str | None:
        """Normalise un code promo en majuscules sans espaces superflus."""
        if value is None:
            return None
        cleaned = value.strip().upper()
        if not cleaned:
            return None
        if len(cleaned) > 50:
            raise ValueError("Le code promo ne peut pas dépasser 50 caractères")
        return cleaned

    @field_validator("share_token")
    @classmethod
    def clean_share_token(cls, value: str | None) -> str | None:
        """Nettoie le jeton de partage et vérifie sa longueur lorsqu'il est renseigné."""
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if len(cleaned) < 4 or len(cleaned) > 64:
            raise ValueError("Le jeton de partage doit contenir entre 4 et 64 caractères")
        return cleaned

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: str | None) -> str | None:
        """Nettoie la description optionnelle."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("image_url")
    @classmethod
    def check_image_url(cls, value: str | None) -> str | None:
        """Valide que l'URL de bannière promotionnelle utilise un schéma autorisé."""
        return validate_safe_image_url(value)

    @field_validator("start_date", "end_date")
    @classmethod
    def normalize_dates(cls, value: datetime) -> datetime:
        """Normalise les dates de validité en UTC."""
        return normalize_utc_datetime(value)

    @field_validator("product_ids")
    @classmethod
    def clean_product_ids(cls, value: list[int]) -> list[int]:
        """Valide et déduplique les identifiants de produits ciblés."""
        return _deduplicate_positive_ids(value, "product_ids")

    @model_validator(mode="after")
    def validate_promotion_rules(self) -> "PromotionCreate":
        """Vérifie la cohérence des dates et du plafond de réduction en pourcentage."""
        if self.end_date <= self.start_date:
            raise ValueError("La date de fin doit être postérieure à la date de début")
        if self.discount_type == DiscountType.PERCENTAGE and self.discount_value > Decimal("100"):
            raise ValueError("Une réduction en pourcentage ne peut pas dépasser 100 %")
        return self


class PromotionUpdate(BaseModel):
    """Données de mise à jour partielle d'une campagne promotionnelle."""

    name: str | None = Field(default=None, max_length=150)
    code: str | None = Field(default=None, max_length=50)
    share_token: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=2000)
    image_url: str | None = Field(default=None, max_length=500)
    discount_type: DiscountType | None = None
    discount_value: Decimal | None = Field(default=None, gt=0, le=MAX_PROMOTION_AMOUNT)
    min_order_amount: Decimal | None = Field(default=None, ge=0, le=MAX_PROMOTION_AMOUNT)
    start_date: datetime | None = None
    end_date: datetime | None = None
    max_uses: int | None = Field(default=None, ge=1, le=MAX_PROMOTION_USES)
    is_active: bool | None = None
    is_public: bool | None = None
    product_ids: list[int] | None = Field(default=None, max_length=200)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        """Nettoie le nom lorsqu'il est renseigné et rejette les valeurs vides."""
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Le nom de la promotion doit contenir au moins 2 caractères")
        return cleaned

    @field_validator("code")
    @classmethod
    def clean_code(cls, value: str | None) -> str | None:
        """Normalise le code promo en majuscules sans espaces superflus."""
        if value is None:
            return None
        cleaned = value.strip().upper()
        if not cleaned:
            return None
        if len(cleaned) > 50:
            raise ValueError("Le code promo ne peut pas dépasser 50 caractères")
        return cleaned

    @field_validator("share_token")
    @classmethod
    def clean_share_token(cls, value: str | None) -> str | None:
        """Nettoie le jeton de partage et vérifie sa longueur lorsqu'il est renseigné."""
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if len(cleaned) < 4 or len(cleaned) > 64:
            raise ValueError("Le jeton de partage doit contenir entre 4 et 64 caractères")
        return cleaned

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: str | None) -> str | None:
        """Nettoie la description optionnelle."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("image_url")
    @classmethod
    def check_image_url(cls, value: str | None) -> str | None:
        """Valide que l'URL de bannière promotionnelle utilise un schéma autorisé."""
        return validate_safe_image_url(value)

    @field_validator("start_date", "end_date")
    @classmethod
    def normalize_dates(cls, value: datetime | None) -> datetime | None:
        """Normalise les dates fournies en UTC."""
        if value is None:
            return None
        return normalize_utc_datetime(value)

    @field_validator("product_ids")
    @classmethod
    def clean_product_ids(cls, value: list[int] | None) -> list[int] | None:
        """Valide et déduplique les identifiants de produits ciblés."""
        if value is None:
            return None
        return _deduplicate_positive_ids(value, "product_ids")

    @model_validator(mode="after")
    def validate_non_null_fields_and_period(self) -> "PromotionUpdate":
        """Rejette les valeurs null explicites sur les champs obligatoires et vérifie la cohérence."""
        non_nullable = (
            "name",
            "discount_type",
            "discount_value",
            "min_order_amount",
            "start_date",
            "end_date",
            "is_active",
            "is_public",
        )
        for field_name in non_nullable:
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"Le champ '{field_name}' ne peut pas être null")
        if "product_ids" in self.model_fields_set and self.product_ids is None:
            raise ValueError("Utilisez une liste vide [] pour retirer le ciblage produit")
        if self.start_date is not None and self.end_date is not None and self.end_date <= self.start_date:
            raise ValueError("La date de fin doit être postérieure à la date de début")
        if (
            self.discount_type == DiscountType.PERCENTAGE
            and self.discount_value is not None
            and self.discount_value > Decimal("100")
        ):
            raise ValueError("Une réduction en pourcentage ne peut pas dépasser 100 %")
        return self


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

    product_id: int = Field(gt=0)
    quantity: int = Field(default=1, ge=1, le=500)
    option_ids: list[int] = Field(default_factory=list, max_length=20)

    @field_validator("option_ids")
    @classmethod
    def clean_option_ids(cls, value: list[int]) -> list[int]:
        """Valide et déduplique les identifiants d'options de personnalisation."""
        return _deduplicate_positive_ids(value, "option_ids")


class PromotionValidateRequest(BaseModel):
    """Demande publique de validation d'un coupon ou d'un lien de promotion."""

    promotion_code: str | None = Field(default=None, max_length=50)
    promotion_link_token: str | None = Field(default=None, max_length=64)
    items: list[PromotionValidateItem] = Field(min_length=1, max_length=50)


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
    """Indicateurs agrégés de performance commerciale d'une promotion en montants décimaux exacts."""

    promotion_id: int
    name: str
    code: str | None
    orders_count: int
    total_sales: Decimal
    total_discount_given: Decimal
    estimated_gross_margin: Decimal
