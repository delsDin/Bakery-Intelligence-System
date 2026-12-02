"""Permissions granulaires déclarées par le module tracking."""

from app.core.permissions import PermissionSpec

TRACKING_ANALYTICS_READ = "tracking:analytics:read"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(TRACKING_ANALYTICS_READ, "tracking", "Consulter les analyses comportementales et profils d'intérêt clients", frozenset({"admin", "commercial"})),
)
