"""Modèles SQLAlchemy des ingrédients et recettes de fabrication.

Ce module définit les tables ingredients, recipes et recipe_items avec les
contraintes de positivité sur les coûts, stocks et quantités.
"""

from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.modules.catalog.models import Product


class Ingredient(Base, TimestampMixin):
    """Matière première suivie en stock et utilisée dans les recettes."""

    __tablename__ = "ingredients"
    __table_args__ = (
        CheckConstraint("unit_cost >= 0", name="ck_ingredients_unit_cost_non_negative"),
        CheckConstraint("current_stock >= 0", name="ck_ingredients_current_stock_non_negative"),
        CheckConstraint("min_stock_alert >= 0", name="ck_ingredients_min_stock_alert_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(150), unique=True, nullable=False, index=True)
    unit: Mapped[str] = mapped_column(String(30), nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(12, 4), default=Decimal("0.0000"), nullable=False)
    current_stock: Mapped[Decimal] = mapped_column(Numeric(12, 3), default=Decimal("0.000"), nullable=False)
    min_stock_alert: Mapped[Decimal] = mapped_column(Numeric(12, 3), default=Decimal("0.000"), nullable=False)


class Recipe(Base, TimestampMixin):
    """Recette de fabrication associée à un produit."""

    __tablename__ = "recipes"
    __table_args__ = (
        CheckConstraint("yield_quantity > 0", name="ck_recipes_yield_quantity_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    product_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("products.id", ondelete="CASCADE"), unique=True, nullable=False, index=True
    )
    instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    yield_quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    product: Mapped["Product"] = relationship("Product", back_populates="recipe")
    items: Mapped[list["RecipeItem"]] = relationship(
        "RecipeItem", back_populates="recipe", cascade="all, delete-orphan", lazy="selectin"
    )


class RecipeItem(Base):
    """Ligne d'ingrédient et quantité nécessaire pour une recette."""

    __tablename__ = "recipe_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_recipe_items_quantity_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    recipe_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("recipes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ingredient_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ingredients.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 3), nullable=False)

    recipe: Mapped[Recipe] = relationship("Recipe", back_populates="items")
    ingredient: Mapped[Ingredient] = relationship("Ingredient", lazy="selectin")
