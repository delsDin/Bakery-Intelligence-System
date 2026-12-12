"""Modèle SQLAlchemy des mouvements de stock d'ingrédients.

Ce module définit la table stock_movements pour tracer les entrées, sorties,
ajustements et pertes de matières premières avec contrainte de quantité positive.
"""

from decimal import Decimal
import enum

from sqlalchemy import CheckConstraint, Enum, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class StockMovementType(str, enum.Enum):
    """Nature d'un mouvement de stock."""

    IN = "entree"
    OUT = "sortie"
    ADJUSTMENT = "ajustement"
    WASTE = "perte"


class StockMovement(Base, TimestampMixin):
    """Enregistrement horodaté d'un mouvement de stock."""

    __tablename__ = "stock_movements"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_stock_movements_quantity_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    ingredient_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ingredients.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    order_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("orders.id", name="fk_stock_movements_order_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    movement_type: Mapped[StockMovementType] = mapped_column(
        Enum(StockMovementType, native_enum=False), nullable=False
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 3), nullable=False)
    unit_cost: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
