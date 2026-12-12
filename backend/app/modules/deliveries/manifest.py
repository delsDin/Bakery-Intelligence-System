"""Manifeste déclaratif du module livraisons et suivi GPS."""

from app.core.modules import ModuleManifest
from app.modules.deliveries import router as deliveries_router
from app.modules.deliveries.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="deliveries",
    display_name="Livraisons, Portail Livreur et Suivi GPS",
    description="Zones tarifaires, gestion des livreurs, portail livreur sécurisé par code PIN et suivi temps réel REST/WebSocket.",
    required=False,
    dependencies=("orders",),
    openapi_tags=(
        {"name": "Livraisons et Suivi GPS", "description": "Zones, livreurs, portail tournée, confirmation PIN et flux GPS temps réel."},
    ),
    permissions=PERMISSIONS,
    routers=(deliveries_router.router,),
)
