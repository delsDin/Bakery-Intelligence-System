"""Schémas Pydantic pour la collecte et l'analyse du suivi comportemental.

Définit les payloads d'enregistrement unitaire et par lot des interactions
utilisateur (vues, temps passé, clics, recherches, panier, conversions), le
rattachement de session anonyme ainsi que les réponses analytiques agrégées.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.modules.tracking.models import BehaviorEventType


class BehaviorEventCreate(BaseModel):
    """Événement comportemental envoyé par le navigateur ou l'application cliente."""

    session_id: str = Field(min_length=4, max_length=100)
    event_type: BehaviorEventType
    page_path: str | None = Field(default=None, max_length=255)
    element_id: str | None = Field(default=None, max_length=120)
    product_id: int | None = None
    category_id: int | None = None
    promotion_id: int | None = None
    search_query: str | None = Field(default=None, max_length=200)
    duration_ms: int | None = Field(default=None, ge=0, le=3_600_000)
    scroll_depth_pct: int | None = Field(default=None, ge=0, le=100)
    referrer: str | None = Field(default=None, max_length=500)
    metadata: dict[str, Any] | None = None


class BehaviorEventBatchCreate(BaseModel):
    """Lot d'événements comportementaux envoyés en une seule requête HTTP."""

    events: list[BehaviorEventCreate] = Field(min_length=1, max_length=50)


class BehaviorEventOut(BaseModel):
    """Représentation d'un événement comportemental enregistré."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    session_id: str
    customer_id: int | None
    event_type: BehaviorEventType
    page_path: str | None
    element_id: str | None
    product_id: int | None
    category_id: int | None
    promotion_id: int | None
    search_query: str | None
    duration_ms: int | None
    scroll_depth_pct: int | None
    created_at: datetime


class BehaviorBatchOut(BaseModel):
    """Résumé d'insertion d'un lot d'événements comportementaux."""

    recorded_count: int


class LinkSessionRequest(BaseModel):
    """Demande de rattachement d'une session anonyme au compte client connecté."""

    session_id: str = Field(min_length=4, max_length=100)


class LinkSessionOut(BaseModel):
    """Résultat du rattachement d'événements anonymes à un client."""

    session_id: str
    customer_id: int
    linked_events_count: int


class AnonymizeBehaviorOut(BaseModel):
    """Résultat d'anonymisation RGPD de l'historique comportemental d'un client."""

    customer_id: int
    anonymized_events_count: int


class BehaviorAnalyticsSummaryOut(BaseModel):
    """Synthèse globale d'engagement comportemental et d'entonnoir de conversion."""

    period_days: int
    total_events: int
    unique_sessions: int
    identified_customers: int
    events_by_type: dict[str, int]
    top_viewed_products: list[dict[str, Any]]
    top_engaged_products: list[dict[str, Any]]
    top_clicked_elements: list[dict[str, Any]]
    top_searches: list[dict[str, Any]]
    conversion_funnel: dict[str, Any]


class CustomerBehaviorProfileOut(BaseModel):
    """Profil comportemental et centres d'intérêt d'un client spécifique."""

    customer_id: int
    customer_name: str
    period_days: int
    total_events: int
    product_interests: list[dict[str, Any]]
    recent_searches: list[str]
    recent_clicks: list[str]

