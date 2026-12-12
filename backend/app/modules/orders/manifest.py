"""Manifeste déclaratif du module commandes multicanales."""

from app.core.modules import ModuleManifest
from app.modules.orders import router as orders_router
from app.modules.orders.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="orders",
    display_name="Commandes Multicanales et Commande Invité",
    description="Cycle de vie complet des commandes (web, invité, atelier, WhatsApp, téléphone), historisation des prix et machine à états.",
    required=True,
    dependencies=("core_auth", "customers", "catalog"),
    openapi_tags=(
        {"name": "Commandes", "description": "Commandes client, commandes invité sans compte, saisie staff et machine à états."},
    ),
    permissions=PERMISSIONS,
    routers=(orders_router.router,),
)
