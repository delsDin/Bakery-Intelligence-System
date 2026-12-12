from decimal import Decimal
import re
from typing import Any
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.security import validate_safe_image_url

SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _validate_slug(value: str) -> str:
    cleaned = value.strip().lower()
    if not SLUG_PATTERN.match(cleaned):
        raise ValueError("Le slug doit contenir uniquement des lettres minuscules, chiffres et tirets (ex. tarte-citron).")
    return cleaned


def _strip_non_empty(value: str, *, min_len: int = 1) -> str:
    cleaned = value.strip()
    if len(cleaned) < min_len:
        raise ValueError(f"Ce champ doit contenir au moins {min_len} caractère(s) non vide(s).")
    return cleaned


def _reject_explicit_nulls(model: BaseModel, non_nullable_fields: tuple[str, ...]) -> None:
    for field_name in non_nullable_fields:
        if field_name in model.model_fields_set and getattr(model, field_name) is None:
            raise ValueError(f"Le champ '{field_name}' ne peut pas être null.")


class CategoryCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    slug: str = Field(min_length=2, max_length=140)
    description: str | None = None
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        return _strip_non_empty(value, min_len=2)

    @field_validator("slug")
    @classmethod
    def check_slug(cls, value: str) -> str:
        return _validate_slug(value)


class CategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = None
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str | None) -> str | None:
        return _strip_non_empty(value, min_len=2) if value is not None else None

    @model_validator(mode="after")
    def check_no_explicit_nulls(self) -> "CategoryUpdate":
        _reject_explicit_nulls(self, ("name", "is_active"))
        return self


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

    @field_validator("option_type")
    @classmethod
    def check_option_type(cls, value: str) -> str:
        return _strip_non_empty(value, min_len=2)

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        return _strip_non_empty(value, min_len=1)


class ProductOptionUpdate(BaseModel):
    option_type: str | None = Field(default=None, min_length=2, max_length=50)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    price_delta: Decimal | None = Field(default=None, ge=0)
    is_active: bool | None = None

    @field_validator("option_type")
    @classmethod
    def check_option_type(cls, value: str | None) -> str | None:
        return _strip_non_empty(value, min_len=2) if value is not None else None

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str | None) -> str | None:
        return _strip_non_empty(value, min_len=1) if value is not None else None

    @model_validator(mode="after")
    def check_no_explicit_nulls(self) -> "ProductOptionUpdate":
        _reject_explicit_nulls(self, ("option_type", "name", "price_delta", "is_active"))
        return self


class ProductOptionOut(BaseModel):
    """Représentation en lecture d'une option produit (découplée des validateurs d'entrée)."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    option_type: str
    name: str
    price_delta: Decimal
    is_active: bool = True


class ProductCreate(BaseModel):
    category_id: int
    name: str = Field(min_length=2, max_length=160)
    slug: str = Field(min_length=2, max_length=180)
    description: str | None = None
    image_url: str | None = Field(default=None, max_length=500)
    base_price: Decimal = Field(gt=0)
    packaging_cost: Decimal = Field(default=Decimal("0.00"), ge=0)
    min_prep_hours: int = Field(default=24, ge=0)
    special_conditions: str | None = None
    is_featured: bool = False
    is_new: bool = False
    is_available: bool = True
    options: list[ProductOptionCreate] = []

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        return _strip_non_empty(value, min_len=2)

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
    image_url: str | None = Field(default=None, max_length=500)
    base_price: Decimal | None = Field(default=None, gt=0)
    packaging_cost: Decimal | None = Field(default=None, ge=0)
    min_prep_hours: int | None = Field(default=None, ge=0)
    special_conditions: str | None = None
    is_featured: bool | None = None
    is_new: bool | None = None
    is_available: bool | None = None
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str | None) -> str | None:
        return _strip_non_empty(value, min_len=2) if value is not None else None

    @field_validator("image_url")
    @classmethod
    def check_image_url(cls, value: str | None) -> str | None:
        return validate_safe_image_url(value)

    @model_validator(mode="after")
    def check_no_explicit_nulls(self) -> "ProductUpdate":
        _reject_explicit_nulls(
            self,
            (
                "category_id",
                "name",
                "base_price",
                "packaging_cost",
                "min_prep_hours",
                "is_featured",
                "is_new",
                "is_available",
                "is_active",
            ),
        )
        return self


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

    @field_validator("alt_text")
    @classmethod
    def check_alt_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned if cleaned else None

    @model_validator(mode="after")
    def check_no_explicit_nulls(self) -> "ProductImageUpdate":
        _reject_explicit_nulls(self, ("display_order", "is_primary"))
        return self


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

    @classmethod
    def from_product(cls, product: Any) -> "ProductPublicOut":
        """Sérialise un produit ORM pour les clients (sans packaging_cost, options actives uniquement)."""
        active_options = [ProductOptionOut.model_validate(opt) for opt in product.options if opt.is_active]
        images = [ProductImageOut.model_validate(img) for img in getattr(product, "images", [])]
        return cls(
            id=product.id,
            category_id=product.category_id,
            name=product.name,
            slug=product.slug,
            description=product.description,
            image_url=product.image_url,
            base_price=product.base_price,
            min_prep_hours=product.min_prep_hours,
            special_conditions=product.special_conditions,
            is_featured=product.is_featured,
            is_new=product.is_new,
            is_available=product.is_available,
            is_active=product.is_active,
            options=active_options,
            images=images,
        )


class ProductOut(ProductPublicOut):
    """Fiche produit complète destinée au back-office administrateur (inclut packaging_cost)."""

    packaging_cost: Decimal
