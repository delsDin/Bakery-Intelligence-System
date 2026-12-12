"""Manifeste déclaratif du module clients et notifications."""

from app.core.modules import ModuleManifest
from app.modules.customers import customers_router, notifications_router
from app.modules.customers.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="customers",
    display_name="Clients, Adresses et Notifications",
    description="Gestion du CRM client, du carnet d'adresses, des recommandations personnalisées et des notifications.",
    required=True,
    dependencies=("core_auth",),
    openapi_tags=(
        {"name": "Clients", "description": "Fiches clients, profil autonome, adresses de livraison et recommandations."},
        {"name": "Notifications", "description": "Journal et envoi de notifications in-app, email, SMS et WhatsApp."},
    ),
    permissions=PERMISSIONS,
    routers=(customers_router.router, notifications_router.router),
)
