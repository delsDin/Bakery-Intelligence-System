"""Manifeste déclaratif du module fidélité, favoris et avis clients."""

from app.core.modules import ModuleManifest
from app.modules.engagement import router as engagement_router
from app.modules.engagement.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="engagement",
    display_name="Fidélité, Favoris et Avis Clients",
    description="Produits favoris, avis clients modérés et progression automatique des récompenses de fidélité.",
    required=False,
    dependencies=("catalog", "customers", "orders"),
    openapi_tags=(
        {"name": "Engagement et Fidélité", "description": "Favoris clients, avis produits modérés et récompenses fidélité."},
    ),
    permissions=PERMISSIONS,
    routers=(engagement_router.router,),
)
