"""Manifeste déclaratif du module recettes, production et stocks."""

from app.core.modules import ModuleManifest
from app.modules.production_inventory import inventory_router, recipes_router
from app.modules.production_inventory.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="production_inventory",
    display_name="Recettes, Coûts de Production et Stocks",
    description="Gestion des matières premières, fiches recettes, coûts de revient, besoins de production et mouvements de stock.",
    required=False,
    dependencies=("catalog",),
    openapi_tags=(
        {"name": "Recettes et Ingrédients", "description": "Fiches ingrédients, recettes, coûts de production et besoins atelier."},
        {"name": "Stocks", "description": "Alertes de seuil bas et mouvements transactionnels de stock."},
    ),
    permissions=PERMISSIONS,
    routers=(recipes_router.router, inventory_router.router),
)
