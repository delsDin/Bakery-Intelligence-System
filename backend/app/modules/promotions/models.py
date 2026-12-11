"""Modèles SQLAlchemy des promotions et du ciblage produit.

Ce module définit les tables promotions et promotion_products ainsi que les
contraintes sur les dates, valeurs de réduction et compteurs d'utilisation.
"""

from datetime import datetime
from decimal import Decimal
import enum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin


class DiscountType(str, enum.Enum):
    """Type de réduction applicable sur une promotion."""

    PERCENTAGE = "percentage"
    FIXED = "fixed"


class Promotion(Base, TimestampMixin):
    """Offre promotionnelle périodique ou code de réduction."""

    __tablename__ = "promotions"
    __table_args__ = (
        CheckConstraint("discount_value > 0", name="ck_promotions_discount_value_positive"),
        CheckConstraint("min_order_amount >= 0", name="ck_promotions_min_order_non_negative"),
        CheckConstraint("current_uses >= 0", name="ck_promotions_current_uses_non_negative"),
        CheckConstraint("end_date > start_date", name="ck_promotions_valid_period"),
        Index(
            "uq_promotions_code_lower",
            text("lower(code)"),
            unique=True,
            postgresql_where=text("code IS NOT NULL"),
            sqlite_where=text("code IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    code: Mapped[str | None] = mapped_column(String(50), unique=True, nullable=True, index=True)
    share_token: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    discount_type: Mapped[DiscountType] = mapped_column(
        Enum(DiscountType, native_enum=False), nullable=False
    )
    discount_value: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    min_order_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    start_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    max_uses: Mapped[int | None] = mapped_column(Integer, nullable=True)
    current_uses: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_public: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true(), nullable=False, index=True)

    products: Mapped[list["PromotionProduct"]] = relationship(
        "PromotionProduct", back_populates="promotion", cascade="all, delete-orphan", lazy="selectin"
    )

    @property
    def eligible_product_ids(self) -> list[int]:
        """Retourne les identifiants uniques des produits ciblés par la promotion."""
        return list(dict.fromkeys(pp.product_id for pp in self.products))


class PromotionProduct(Base):
    """Association entre une promotion et les produits éligibles."""

    __tablename__ = "promotion_products"
    __table_args__ = (
        UniqueConstraint("promotion_id", "product_id", name="uq_promotion_products_pair"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    promotion_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("promotions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )

    promotion: Mapped[Promotion] = relationship("Promotion", back_populates="products")
