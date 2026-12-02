"""Permissions granulaires déclarées par le module orders."""

from app.core.permissions import PermissionSpec

ORDERS_READ = "orders:read"
ORDERS_CREATE = "orders:create"
ORDERS_STATUS_UPDATE = "orders:status:update"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(ORDERS_READ, "orders", "Consulter la liste et le détail des commandes", frozenset({"admin", "commercial", "production", "stocks_finances"})),
    PermissionSpec(ORDERS_CREATE, "orders", "Saisir des commandes multicanales pour le compte d'un client", frozenset({"admin", "commercial"})),
    PermissionSpec(ORDERS_STATUS_UPDATE, "orders", "Faire avancer le statut d'une commande dans la machine à états", frozenset({"admin", "commercial", "production"})),
)
