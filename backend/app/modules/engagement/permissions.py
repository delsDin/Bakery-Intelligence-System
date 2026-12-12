"""Permissions granulaires déclarées par le module engagement."""

from app.core.permissions import PermissionSpec

REVIEWS_MODERATE = "engagement:reviews:moderate"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(REVIEWS_MODERATE, "engagement", "Approuver ou masquer les avis clients", frozenset({"admin"})),
)
