"""Modèles SQLAlchemy dédiés aux résultats analytiques et prédictifs.

Définit les tables customer_segments (segmentation RFM et suivi de migration
entre segments) et sales_forecasts (historique des prévisions de demande,
chiffre d'affaires et métriques d'erreur MAE/MAPE par produit).
"""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, utcnow


class CustomerSegment(Base, TimestampMixin):
    """Instantané de segmentation RFM et segment précédent pour détection de dérive."""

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
    previous_segment_label: Mapped[str | None] = mapped_column(String(40), nullable=True)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class SalesForecast(Base, TimestampMixin):
    """Enregistrement historisé d'une prévision de ventes et de sa précision."""

    __tablename__ = "sales_forecasts"
    __table_args__ = (
        CheckConstraint("horizon_days >= 1", name="ck_sales_forecasts_horizon_positive"),
        CheckConstraint("predicted_units >= 0", name="ck_sales_forecasts_units_non_negative"),
        CheckConstraint("predicted_revenue >= 0", name="ck_sales_forecasts_revenue_non_negative"),
        CheckConstraint(
            "actual_units IS NULL OR actual_units >= 0",
            name="ck_sales_forecasts_actual_units_non_negative",
        ),
        CheckConstraint(
            "actual_revenue IS NULL OR actual_revenue >= 0",
            name="ck_sales_forecasts_actual_revenue_non_negative",
        ),
        CheckConstraint(
            "actual_abs_error IS NULL OR actual_abs_error >= 0",
            name="ck_sales_forecasts_actual_abs_error_non_negative",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    product_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("products.id", name="fk_sales_forecasts_product_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    horizon_days: Mapped[int] = mapped_column(Integer, default=7, nullable=False)
    target_start_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    target_end_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    predicted_units: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    predicted_revenue: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    confidence_level: Mapped[str] = mapped_column(String(20), default="low", nullable=False)
    mae: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    mape: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    actual_units: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    actual_revenue: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    actual_abs_error: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    actual_pct_error: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
