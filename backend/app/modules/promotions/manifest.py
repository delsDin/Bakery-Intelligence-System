"""Manifeste déclaratif du module promotions et liens de partage."""

from app.core.modules import ModuleManifest
from app.modules.promotions import router as promotions_router
from app.modules.promotions.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="promotions",
    display_name="Promotions, Coupons et Liens Partageables",
    description="Gestion des codes promo, liens de promotion partageables, ciblage produits et validation panier.",
    required=False,
    dependencies=("catalog", "orders"),
    openapi_tags=(
        {"name": "Promotions", "description": "Offres périodiques, coupons, liens promo partageables et validation de remise."},
    ),
    permissions=PERMISSIONS,
    routers=(promotions_router.router,),
)
