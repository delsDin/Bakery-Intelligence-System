"""Permissions granulaires déclarées par le module promotions."""

from app.core.permissions import PermissionSpec

PROMOTIONS_MANAGE = "promotions:manage"
PROMOTIONS_STATS = "promotions:stats"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(PROMOTIONS_MANAGE, "promotions", "Créer et modifier des campagnes, coupons et liens promo", frozenset({"admin"})),
    PermissionSpec(PROMOTIONS_STATS, "promotions", "Consulter les statistiques de performance des promotions", frozenset({"admin", "commercial", "stocks_finances"})),
)
