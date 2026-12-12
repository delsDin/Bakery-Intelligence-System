"""Permissions granulaires déclarées par le module assistants_whatsapp."""

from app.core.permissions import PermissionSpec

ASSISTANT_STAFF_USE = "assistants_whatsapp:staff:use"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(ASSISTANT_STAFF_USE, "assistants_whatsapp", "Utiliser l'assistant interne et confirmer ses actions proposées", frozenset({"admin", "commercial", "production", "stocks_finances"})),
)
