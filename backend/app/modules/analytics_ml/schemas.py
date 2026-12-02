"""Schémas Pydantic de sortie pour le tableau de bord, l'analytique et le ML.

Fournit des contrats de réponse strictement typés pour la documentation OpenAPI
et la génération automatique de clients TypeScript côté frontend.
"""

from typing import Any

from pydantic import BaseModel


class DashboardProductStatOut(BaseModel):
    """Performance commerciale et marge d'un produit sur la période."""

    product_name: str
    units_sold: int
    revenue: float
    production_cost: float
    estimated_gross_margin: float


class DailySalesPointOut(BaseModel):
    """Point journalier d'évolution du chiffre d'affaires."""

    date: str
    revenue: float


class DashboardKpisOut(BaseModel):
    """Indicateurs clés agrégés du tableau de bord atelier."""

    revenue_today: float
    revenue_month: float
    filtered_revenue: float
    total_orders: int
    pending_orders: int
    pending_deliveries: int
    payments_received: float
    customer_balance_due: float
    total_expenses: float
    low_stock_alerts_count: int
    top_products: list[DashboardProductStatOut]
    most_profitable_products: list[DashboardProductStatOut]
    sales_evolution: list[DailySalesPointOut]


class RfmSegmentOut(BaseModel):
    """Profil de segmentation RFM et alerte de migration d'un client."""

    customer_id: int
    customer_name: str
    phone: str
    recency_days: int
    frequency_count: int
    monetary_total: float
    r_score: int
    f_score: int
    m_score: int
    segment_label: str
    previous_segment_label: str | None = None
    segment_changed: bool = False
    churn_alert: bool = False


class RefreshSegmentsOut(BaseModel):
    """Bilan d'actualisation persistante des segments RFM."""

    segments_updated: int


class SalesForecastOut(BaseModel):
    """Prévision de ventes produit assortie d'indicateurs de fiabilité et calendrier."""

    product_id: int
    product_name: str
    horizon_days: int
    open_horizon_days: int = 0
    observed_days: int
    closed_days_excluded: int = 0
    promo_adjusted_days: int = 0
    predicted_units: float
    predicted_units_min: float
    predicted_units_max: float
    predicted_revenue: float
    confidence_level: str
    reliability_tier: str
    reliability_warning: str | None = None
    seasonality_applied: bool
    mae: float | None = None
    mape: float | None = None
    baseline_mae: float | None = None
    beats_naive_baseline: bool | None = None


class RefreshForecastsOut(BaseModel):
    """Bilan d'actualisation persistante des prévisions de ventes."""

    forecasts_updated: int
    horizon_days: int


class SalesForecastHistoryOut(BaseModel):
    """Enregistrement historique d'une prévision persistée et son évaluation réelle."""

    id: int
    product_id: int
    horizon_days: int
    target_start_date: str | None = None
    target_end_date: str | None = None
    predicted_units: float
    predicted_revenue: float
    actual_units: float | None = None
    actual_revenue: float | None = None
    actual_abs_error: float | None = None
    actual_pct_error: float | None = None
    confidence_level: str
    mae: float | None = None
    mape: float | None = None
    evaluated_at: str | None = None
    computed_at: str


class EvaluateForecastsOut(BaseModel):
    """Résultat d'une passe d'évaluation prévu vs réalisé des prévisions échues."""

    evaluated_count: int
    pending_count: int
    as_of_date: str
    evaluated_forecast_ids: list[int]


class ProductForecastAccuracyOut(BaseModel):
    """Précision réalisée agrégée pour un produit."""

    product_id: int
    product_name: str
    evaluated_count: int
    mae: float | None = None
    mape: float | None = None
    mean_bias: float | None = None


class ForecastAccuracyReportOut(BaseModel):
    """Rapport global prévu vs réalisé sur les prévisions échues."""

    evaluated_count: int
    overall_mae: float | None = None
    overall_mape: float | None = None
    mean_bias: float | None = None
    bias_direction: str
    by_product: list[ProductForecastAccuracyOut]
    recent_evaluations: list[SalesForecastHistoryOut]


class IngredientForecastOut(BaseModel):
    """Prévision de besoin matière première avec pertes, marge et fiabilité."""

    ingredient_id: int
    ingredient_name: str
    unit: str
    horizon_days: int
    predicted_quantity: float
    waste_rate_pct: float
    safety_margin_pct: float
    adjusted_quantity: float
    current_stock: float
    recommended_purchase_quantity: float
    estimated_purchase_cost: float
    reliability_tier: str
    reliability_warning: str | None = None


class PromotionCampaignEvalOut(BaseModel):
    """Performance détaillée d'une campagne promotionnelle."""

    promotion_id: int
    name: str
    code: str | None = None
    is_active: bool
    orders_count: int
    total_sales: float
    total_discount_given: float
    estimated_gross_margin: float
    avg_order_value: float
    aov_uplift_pct: float


class PromotionsEvaluationOut(BaseModel):
    """Évaluation comparative globale des campagnes promotionnelles."""

    baseline_non_promo_orders: int
    baseline_avg_order_value: float
    campaigns: list[PromotionCampaignEvalOut]


class DataReadinessModelOut(BaseModel):
    """État de préparation des données pour un modèle ML avancé."""

    model: str
    status: str
    ready: bool
    progress_pct: float
    criteria: list[dict[str, Any]]


class DataReadinessOut(BaseModel):
    """Rapport de maturité des données collectées avant entraînement ML avancé."""

    collected_metrics: dict[str, int]
    overall_status: str
    models: list[DataReadinessModelOut]


class ProductRecommendationOut(BaseModel):
    """Produit recommandé par co-occurrence, profil client ou démarrage à froid."""

    product_id: int
    product_name: str
    base_price: float
    image_url: str | None = None
    co_occurrence_count: int = 0
    confidence: float = 0.0
    lift: float = 0.0
    source: str

