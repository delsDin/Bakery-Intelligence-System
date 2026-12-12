"""Schémas Pydantic du module recettes, ingrédients et mouvements de stock."""

from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field

from app.modules.production_inventory.models import StockMovementType

class IngredientCreate(BaseModel):
    name: str = Field(min_length=2, max_length=150)
    unit: str = Field(min_length=1, max_length=30)
    unit_cost: Decimal = Field(default=Decimal("0.0000"), ge=0)
    current_stock: Decimal = Field(default=Decimal("0.000"), ge=0)
    min_stock_alert: Decimal = Field(default=Decimal("0.000"), ge=0)


class IngredientUpdate(BaseModel):
    name: str | None = None
    unit: str | None = None
    unit_cost: Decimal | None = Field(default=None, ge=0)
    min_stock_alert: Decimal | None = Field(default=None, ge=0)


class IngredientOut(IngredientCreate):
    model_config = ConfigDict(from_attributes=True)
    id: int


class RecipeItemInput(BaseModel):
    ingredient_id: int
    quantity: Decimal = Field(gt=0)


class RecipeCreate(BaseModel):
    product_id: int
    instructions: str | None = None
    yield_quantity: int = Field(default=1, ge=1)
    items: list[RecipeItemInput] = Field(min_length=1)


class RecipeItemDetailOut(BaseModel):
    id: int
    ingredient_id: int
    ingredient_name: str
    unit: str
    quantity: Decimal
    unit_cost: Decimal


class RecipeDetailOut(BaseModel):
    id: int
    product_id: int
    product_name: str
    instructions: str | None
    yield_quantity: int
    items: list[RecipeItemDetailOut]


class RecipeCostOut(BaseModel):
    recipe_id: int
    product_id: int
    ingredients_cost: Decimal
    packaging_cost: Decimal
    total_production_cost: Decimal
    selling_price: Decimal
    estimated_gross_margin: Decimal


class StockMovementCreate(BaseModel):
    ingredient_id: int
    movement_type: StockMovementType
    quantity: Decimal = Field(gt=0)
    unit_cost: Decimal | None = Field(default=None, ge=0)
    reason: str | None = None
    notes: str | None = None


class StockMovementOut(StockMovementCreate):
    model_config = ConfigDict(from_attributes=True)
    id: int
    created_at: datetime


