"""Permissions granulaires déclarées par le module deliveries."""

from app.core.permissions import PermissionSpec

DELIVERIES_ZONES_MANAGE = "deliveries:zones:manage"
DELIVERIES_COURIERS_MANAGE = "deliveries:couriers:manage"
DELIVERIES_DISPATCH = "deliveries:dispatch"
DELIVERIES_COURIER_PORTAL = "deliveries:courier:portal"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(DELIVERIES_ZONES_MANAGE, "deliveries", "Créer et modifier les zones tarifaires de livraison", frozenset({"admin"})),
    PermissionSpec(DELIVERIES_COURIERS_MANAGE, "deliveries", "Gérer les profils livreurs", frozenset({"admin", "commercial"})),
    PermissionSpec(DELIVERIES_DISPATCH, "deliveries", "Affecter des livreurs et superviser les livraisons", frozenset({"admin", "commercial", "production"})),
    PermissionSpec(DELIVERIES_COURIER_PORTAL, "deliveries", "Accéder au portail livreur, remonter le GPS et confirmer la remise", frozenset({"admin", "livreur"})),
)
