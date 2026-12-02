"""Modèles SQLAlchemy dédiés aux résultats analytiques et prédictifs.

Définit les tables customer_segments (segmentation RFM des clients) et
sales_forecasts (prévisions de demande et de chiffre d'affaires par produit)
alimentées par le service analytique et les exécutions périodiques.
"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, utcnow


class CustomerSegment(Base, TimestampMixin):
    """Instantané de segmentation RFM calculé pour un client."""

    __tablename__ = "customer_segments"
    __table_args__ = (
        CheckConstraint("recency_days >= 0", name="ck_customer_segments_recency_non_negative"),
        CheckConstraint("frequency_count >= 0", name="ck_customer_segments_frequency_non_negative"),
        CheckConstraint("monetary_total >= 0", name="ck_customer_segments_monetary_non_negative"),
        CheckConstraint("r_score >= 1 AND r_score <= 5", name="ck_customer_segments_r_score_range"),
        CheckConstraint("f_score >= 1 AND f_score <= 5", name="ck_customer_segments_f_score_range"),
        CheckConstraint("m_score >= 1 AND m_score <= 5", name="ck_customer_segments_m_score_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    customer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("customers.id", name="fk_customer_segments_customer_id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    recency_days: Mapped[int] = mapped_column(Integer, nullable=False)
    frequency_count: Mapped[int] = mapped_column(Integer, nullable=False)
    monetary_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    r_score: Mapped[int] = mapped_column(Integer, nullable=False)
    f_score: Mapped[int] = mapped_column(Integer, nullable=False)
    m_score: Mapped[int] = mapped_column(Integer, nullable=False)
    segment_label: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class SalesForecast(Base, TimestampMixin):
    """Prévision de volume et de chiffre d'affaires pour un produit sur un horizon donné."""

    __tablename__ = "sales_forecasts"
    __table_args__ = (
        CheckConstraint("horizon_days >= 1", name="ck_sales_forecasts_horizon_positive"),
        CheckConstraint("predicted_units >= 0", name="ck_sales_forecasts_units_non_negative"),
        CheckConstraint("predicted_revenue >= 0", name="ck_sales_forecasts_revenue_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    product_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("products.id", name="fk_sales_forecasts_product_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    horizon_days: Mapped[int] = mapped_column(Integer, default=7, nullable=False)
    predicted_units: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    predicted_revenue: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    confidence_level: Mapped[str] = mapped_column(String(20), default="low", nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

