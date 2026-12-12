"""Manifeste déclaratif du module tableau de bord, exports et ML."""

from app.core.modules import ModuleManifest
from app.modules.analytics_ml import router as analytics_router
from app.modules.analytics_ml.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="analytics_ml",
    display_name="Tableau de Bord, Exports et Data Science / ML",
    description="KPI commerciaux et financiers, exports CSV/Excel, segmentation RFM, prévisions de ventes/ingrédients et évaluation de maturité des données.",
    required=False,
    dependencies=("orders",),
    openapi_tags=(
        {"name": "Tableau de Bord et Analytique", "description": "Indicateurs de pilotage, exports, RFM, prévisions et maturité ML."},
    ),
    permissions=PERMISSIONS,
    routers=(analytics_router.router,),
)
