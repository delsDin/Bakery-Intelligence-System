from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.security import validate_safe_image_url


class CategoryCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    slug: str = Field(min_length=2, max_length=140)
    description: str | None = None
    is_active: bool = True


class CategoryUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    is_active: bool | None = None


class CategoryOut(CategoryCreate):
    model_config = ConfigDict(from_attributes=True)
    id: int


class ProductOptionCreate(BaseModel):
    option_type: str = Field(min_length=2, max_length=50)
    name: str = Field(min_length=1, max_length=120)
    price_delta: Decimal = Decimal("0.00")
    is_active: bool = True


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

    @field_validator("image_url")
    @classmethod
    def check_image_url(cls, value: str | None) -> str | None:
        return validate_safe_image_url(value)


class ProductUpdate(BaseModel):
    category_id: int | None = None
    name: str | None = None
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


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    category_id: int
    name: str
    slug: str
    description: str | None
    image_url: str | None
    base_price: Decimal
    packaging_cost: Decimal
    min_prep_hours: int
    special_conditions: str | None
    is_featured: bool
    is_new: bool
    is_available: bool
    is_active: bool
    options: list[ProductOptionOut] = []

