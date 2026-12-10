from decimal import Decimal
import re
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.security import validate_safe_image_url

SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _validate_slug(value: str) -> str:
    cleaned = value.strip().lower()
    if not SLUG_PATTERN.match(cleaned):
        raise ValueError("Le slug doit contenir uniquement des lettres minuscules, chiffres et tirets (ex. tarte-citron).")
    return cleaned


class CategoryCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    slug: str = Field(min_length=2, max_length=140)
    description: str | None = None
    is_active: bool = True

    @field_validator("slug")
    @classmethod
    def check_slug(cls, value: str) -> str:
        return _validate_slug(value)


class CategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = None
    is_active: bool | None = None


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    slug: str
    description: str | None = None
    is_active: bool = True


class ProductOptionCreate(BaseModel):
    option_type: str = Field(min_length=2, max_length=50)
    name: str = Field(min_length=1, max_length=120)
    price_delta: Decimal = Field(default=Decimal("0.00"), ge=0)
    is_active: bool = True


class ProductOptionUpdate(BaseModel):
    option_type: str | None = Field(default=None, min_length=2, max_length=50)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    price_delta: Decimal | None = Field(default=None, ge=0)
    is_active: bool | None = None


class ProductOptionOut(ProductOptionCreate):
    model_config = ConfigDict(from_attributes=True)
    id: int


class ProductCreate(BaseModel):
    category_id: int
    name: str = Field(min_length=2, max_length=160)
    slug: str = Field(min_length=2, max_length=180)
    description: str | None = None
    image_url: str | None = None
    base_price: Decimal = Field(gt=0)
    packaging_cost: Decimal = Field(default=Decimal("0.00"), ge=0)
    min_prep_hours: int = Field(default=24, ge=0)
    special_conditions: str | None = None
    is_featured: bool = False
    is_new: bool = False
    is_available: bool = True
    options: list[ProductOptionCreate] = []

    @field_validator("slug")
    @classmethod
    def check_slug(cls, value: str) -> str:
        return _validate_slug(value)

    @field_validator("image_url")
    @classmethod
    def check_image_url(cls, value: str | None) -> str | None:
        return validate_safe_image_url(value)


class ProductUpdate(BaseModel):
    category_id: int | None = None
    name: str | None = Field(default=None, min_length=2, max_length=160)
    description: str | None = None
    image_url: str | None = None
    base_price: Decimal | None = Field(default=None, gt=0)
    packaging_cost: Decimal | None = Field(default=None, ge=0)
    min_prep_hours: int | None = Field(default=None, ge=0)
    special_conditions: str | None = None
    is_featured: bool | None = None
    is_new: bool | None = None
    is_available: bool | None = None
    is_active: bool | None = None

    @field_validator("image_url")
    @classmethod
    def check_image_url(cls, value: str | None) -> str | None:
        return validate_safe_image_url(value)


class ProductImageOut(BaseModel):
    """Photo appartenant à la galerie optionnelle d'un produit."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    product_id: int
    url: str
    alt_text: str | None = None
    display_order: int = 0
    is_primary: bool = False


class ProductImageUpdate(BaseModel):
    """Mise à jour de l'ordre, du texte alternatif ou du statut principal d'une photo produit."""

    alt_text: str | None = Field(default=None, max_length=200)
    display_order: int | None = Field(default=None, ge=0)
    is_primary: bool | None = None


class ProductPublicOut(BaseModel):
    """Fiche produit publique sans exposition des coûts internes (packaging_cost)."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    category_id: int
    name: str
    slug: str
    description: str | None
    image_url: str | None
    base_price: Decimal
    min_prep_hours: int
    special_conditions: str | None
    is_featured: bool
    is_new: bool
    is_available: bool
    is_active: bool
    options: list[ProductOptionOut] = []
    images: list[ProductImageOut] = []


class ProductOut(ProductPublicOut):
    """Fiche produit complète destinée au back-office administrateur (inclut packaging_cost)."""

    packaging_cost: Decimal
