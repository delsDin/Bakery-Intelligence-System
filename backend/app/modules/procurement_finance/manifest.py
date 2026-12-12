"""Manifeste déclaratif du module approvisionnement et dépenses."""

from app.core.modules import ModuleManifest
from app.modules.procurement_finance import expenses_router, procurement_router
from app.modules.procurement_finance.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="procurement_finance",
    display_name="Fournisseurs, Achats CUMP et Dépenses",
    description="Gestion des fournisseurs, réceptions d'achats avec mise à jour CUMP automatique et suivi des dépenses.",
    required=False,
    dependencies=("production_inventory",),
    openapi_tags=(
        {"name": "Fournisseurs et Achats", "description": "Référentiel fournisseurs et achats liés automatiquement aux stocks et dépenses."},
        {"name": "Dépenses", "description": "Saisie et suivi des charges opérationnelles de l'atelier."},
    ),
    permissions=PERMISSIONS,
    routers=(procurement_router.router, expenses_router.router),
)
