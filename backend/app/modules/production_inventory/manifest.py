"""Manifeste déclaratif du module recettes, production et stocks."""

from app.core.modules import ModuleManifest
from app.modules.production_inventory import inventory_router, planning_router, recipes_router
from app.modules.production_inventory.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="production_inventory",
    display_name="Recettes, Coûts de Production, Planning et Stocks",
    description="Gestion des matières premières, fiches recettes, coûts de revient, planning de fabrication atelier et mouvements de stock.",
    required=False,
    dependencies=("catalog",),
    openapi_tags=(
        {"name": "Recettes et Ingrédients", "description": "Fiches ingrédients, recettes, coûts de production et besoins atelier."},
        {"name": "Stocks", "description": "Alertes de seuil bas et mouvements transactionnels de stock."},
        {"name": "Planning de Production", "description": "Fournées atelier, affectation aux opérateurs, suivi étape par étape et capacité journalière."},
    ),
    permissions=PERMISSIONS,
    routers=(recipes_router.router, inventory_router.router, planning_router.router),
)
