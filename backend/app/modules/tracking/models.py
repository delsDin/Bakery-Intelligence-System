"""Modèle SQLAlchemy des événements de suivi comportemental utilisateur.

Enregistre les interactions des visiteurs anonymes (via session_id) et des
clients authentifiés (consultation de pages et produits, temps passé, clics,
recherches, panier, visites de liens promotionnels et conversions) pour les
analyses UX, marketing et recommandations.
"""

from datetime import datetime, timezone
import enum

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class BehaviorEventType(str, enum.Enum):
    """Type d'interaction comportementale capturée sur la plateforme."""

    PAGE_VIEW = "page_view"
    PRODUCT_VIEW = "product_view"
    PRODUCT_DWELL = "product_dwell"
    CLICK = "click"
    SEARCH = "search"
    ADD_TO_CART = "add_to_cart"
    REMOVE_FROM_CART = "remove_from_cart"
    PROMO_LINK_VISIT = "promo_link_visit"
    CHECKOUT_START = "checkout_start"
    ORDER_COMPLETED = "order_completed"


class UserBehaviorEvent(Base):
    """Événement unitaire de navigation ou d'engagement sur la boutique."""

    __tablename__ = "user_behavior_events"
    __table_args__ = (
        CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name="ck_behavior_duration_non_negative",
        ),
        CheckConstraint(
            "scroll_depth_pct IS NULL OR (scroll_depth_pct >= 0 AND scroll_depth_pct <= 100)",
            name="ck_behavior_scroll_depth_range",
        ),
        Index("ix_behavior_session_created", "session_id", "created_at"),
        Index("ix_behavior_type_created", "event_type", "created_at"),
        Index("ix_behavior_product_type", "product_id", "event_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    session_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    customer_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    event_type: Mapped[BehaviorEventType] = mapped_column(
        Enum(BehaviorEventType, native_enum=False), nullable=False, index=True
    )
    page_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    element_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    product_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    category_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("categories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    promotion_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("promotions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    search_query: Mapped[str | None] = mapped_column(String(200), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    scroll_depth_pct: Mapped[int | None] = mapped_column(Integer, nullable=True)
    referrer: Mapped[str | None] = mapped_column(String(500), nullable=True)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        index=True,
    )

