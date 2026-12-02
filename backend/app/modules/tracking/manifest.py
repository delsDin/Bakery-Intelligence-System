"""Manifeste déclaratif du module suivi comportemental."""

from app.core.modules import ModuleManifest
from app.modules.tracking import router as tracking_router
from app.modules.tracking.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="tracking",
    display_name="Suivi Comportemental Utilisateur",
    description="Collecte des consultations, durées d'attention, clics, recherches et entonnoir de conversion avec rattachement de session.",
    required=False,
    dependencies=("catalog", "customers"),
    openapi_tags=(
        {"name": "Suivi Comportemental", "description": "Collecte d'événements UX, rattachement de session et tableaux d'engagement."},
    ),
    permissions=PERMISSIONS,
    routers=(tracking_router.router,),
)
