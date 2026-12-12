"""Manifeste déclaratif du module paiements."""

from app.core.modules import ModuleManifest
from app.modules.payments import router as payments_router
from app.modules.payments.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="payments",
    display_name="Paiements, Acomptes et Soldes",
    description="Encaissements espèces et Mobile Money, garde-fou anti-surpaiement et suivi des soldes clients.",
    required=False,
    dependencies=("orders",),
    openapi_tags=(
        {"name": "Paiements", "description": "Enregistrement, validation et historique des règlements et acomptes."},
    ),
    permissions=PERMISSIONS,
    routers=(payments_router.router,),
)
