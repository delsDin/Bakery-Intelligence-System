"""Permissions granulaires déclarées par le module customers."""

from app.core.permissions import PermissionSpec

CUSTOMERS_READ = "customers:read"
CUSTOMERS_WRITE = "customers:write"
NOTIFICATIONS_READ = "customers:notifications:read"
NOTIFICATIONS_SEND = "customers:notifications:send"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(CUSTOMERS_READ, "customers", "Rechercher et consulter les fiches clients", frozenset({"admin", "commercial"})),
    PermissionSpec(CUSTOMERS_WRITE, "customers", "Créer et mettre à jour des fiches clients", frozenset({"admin", "commercial"})),
    PermissionSpec(NOTIFICATIONS_READ, "customers", "Consulter l'historique et l'état des canaux de notification", frozenset({"admin", "commercial"})),
    PermissionSpec(NOTIFICATIONS_SEND, "customers", "Créer, envoyer et relancer des notifications clients", frozenset({"admin", "commercial"})),
)
