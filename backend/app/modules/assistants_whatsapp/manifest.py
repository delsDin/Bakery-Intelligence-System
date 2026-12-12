"""Manifeste déclaratif du module assistants intelligents et WhatsApp."""

from app.core.modules import ModuleManifest
from app.modules.assistants_whatsapp import assistant_router, whatsapp_router
from app.modules.assistants_whatsapp.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="assistants_whatsapp",
    display_name="Assistants Intelligents et Automatisation WhatsApp",
    description="Assistant client conversationnel, assistant personnel avec confirmation humaine et webhook WhatsApp Cloud API.",
    required=False,
    dependencies=("catalog", "orders"),
    openapi_tags=(
        {"name": "Assistants Intelligents", "description": "Assistant client conversationnel et assistant interne actionnable."},
        {"name": "Automatisation WhatsApp", "description": "Webhooks Meta WhatsApp Cloud API vérifiés par signature HMAC."},
    ),
    permissions=PERMISSIONS,
    routers=(assistant_router.router, whatsapp_router.router),
)
