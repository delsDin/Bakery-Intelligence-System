"""Permissions granulaires déclarées par le module analytics_ml."""

from app.core.permissions import PermissionSpec

ANALYTICS_DASHBOARD_READ = "analytics_ml:dashboard:read"
ANALYTICS_EXPORTS_ORDERS_READ = "analytics_ml:exports:orders"
ANALYTICS_EXPORTS_FINANCE_READ = "analytics_ml:exports:finance"
ANALYTICS_SEGMENTS_READ = "analytics_ml:segments:read"
ANALYTICS_FORECASTS_SALES_READ = "analytics_ml:forecasts:sales"
ANALYTICS_FORECASTS_INGREDIENTS_READ = "analytics_ml:forecasts:ingredients"
ANALYTICS_PROMOTIONS_READ = "analytics_ml:promotions:read"
ANALYTICS_ML_REFRESH = "analytics_ml:ml:refresh"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(
        ANALYTICS_DASHBOARD_READ,
        "analytics_ml",
        "Consulter le tableau de bord et les KPI globaux",
        frozenset({"admin", "commercial", "stocks_finances"}),
    ),
    PermissionSpec(
        ANALYTICS_EXPORTS_ORDERS_READ,
        "analytics_ml",
        "Télécharger les exports CSV et Excel des commandes",
        frozenset({"admin", "commercial", "stocks_finances"}),
    ),
    PermissionSpec(
        ANALYTICS_EXPORTS_FINANCE_READ,
        "analytics_ml",
        "Télécharger les exports financiers (rentabilité et dépenses)",
        frozenset({"admin", "stocks_finances"}),
    ),
    PermissionSpec(
        ANALYTICS_SEGMENTS_READ,
        "analytics_ml",
        "Consulter la segmentation RFM et la maturité des données ML",
        frozenset({"admin", "commercial"}),
    ),
    PermissionSpec(
        ANALYTICS_FORECASTS_SALES_READ,
        "analytics_ml",
        "Consulter les prévisions de ventes et leur historique",
        frozenset({"admin", "commercial", "production", "stocks_finances"}),
    ),
    PermissionSpec(
        ANALYTICS_FORECASTS_INGREDIENTS_READ,
        "analytics_ml",
        "Consulter les prévisions de besoins en matières premières",
        frozenset({"admin", "production", "stocks_finances"}),
    ),
    PermissionSpec(
        ANALYTICS_PROMOTIONS_READ,
        "analytics_ml",
        "Consulter l'évaluation de performance des promotions",
        frozenset({"admin", "commercial", "stocks_finances"}),
    ),
    PermissionSpec(
        ANALYTICS_ML_REFRESH,
        "analytics_ml",
        "Déclencher le recalcul persistant des segments RFM et prévisions",
        frozenset({"admin"}),
    ),
)
