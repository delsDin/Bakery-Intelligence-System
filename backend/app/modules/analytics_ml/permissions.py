"""Permissions granulaires déclarées par le module analytics_ml."""

from app.core.permissions import PermissionSpec

ANALYTICS_DASHBOARD_READ = "analytics_ml:dashboard:read"
ANALYTICS_EXPORTS_READ = "analytics_ml:exports:read"
ANALYTICS_ML_READ = "analytics_ml:ml:read"
ANALYTICS_ML_REFRESH = "analytics_ml:ml:refresh"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(ANALYTICS_DASHBOARD_READ, "analytics_ml", "Consulter le tableau de bord et les KPI globaux", frozenset({"admin", "commercial", "stocks_finances"})),
    PermissionSpec(ANALYTICS_EXPORTS_READ, "analytics_ml", "Télécharger les exports CSV et Excel", frozenset({"admin", "commercial", "stocks_finances"})),
    PermissionSpec(ANALYTICS_ML_READ, "analytics_ml", "Consulter la segmentation RFM, prévisions et maturité des données", frozenset({"admin", "commercial", "production", "stocks_finances"})),
    PermissionSpec(ANALYTICS_ML_REFRESH, "analytics_ml", "Déclencher le recalcul persistant des segments RFM et prévisions", frozenset({"admin"})),
)
