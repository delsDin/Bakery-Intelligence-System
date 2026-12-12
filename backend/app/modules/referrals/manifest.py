"""Manifeste déclaratif du module parrainage et portefeuille interne."""

from app.core.modules import ModuleManifest
from app.modules.referrals import router as referrals_router
from app.modules.referrals.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="referrals",
    display_name="Parrainage et Portefeuille Interne",
    description="Codes de parrainage, récompenses configurables (crédit interne non retirable, coupon, cadeau) et grand livre wallet.",
    required=False,
    dependencies=("customers", "orders"),
    openapi_tags=(
        {"name": "Parrainage et Portefeuille", "description": "Programme de parrainage et solde portefeuille interne non retirable."},
    ),
    permissions=PERMISSIONS,
    routers=(referrals_router.router,),
)
