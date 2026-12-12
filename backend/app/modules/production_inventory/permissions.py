"""Permissions granulaires déclarées par le module production_inventory."""

from app.core.permissions import PermissionSpec

INGREDIENTS_READ = "production_inventory:ingredients:read"
INGREDIENTS_MANAGE = "production_inventory:ingredients:manage"
RECIPES_MANAGE = "production_inventory:recipes:manage"
STOCK_MOVEMENTS_MANAGE = "production_inventory:stock:manage"
PRODUCTION_PLANNING_READ = "production_inventory:planning:read"
PRODUCTION_PLANNING_MANAGE = "production_inventory:planning:manage"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(INGREDIENTS_READ, "production_inventory", "Consulter les ingrédients, alertes de stock et besoins de production", frozenset({"admin", "production", "stocks_finances"})),
    PermissionSpec(INGREDIENTS_MANAGE, "production_inventory", "Créer et mettre à jour les fiches ingrédients", frozenset({"admin", "stocks_finances"})),
    PermissionSpec(RECIPES_MANAGE, "production_inventory", "Créer ou remplacer les recettes produits", frozenset({"admin", "production"})),
    PermissionSpec(STOCK_MOVEMENTS_MANAGE, "production_inventory", "Saisir des entrées, sorties, ajustements et pertes de stock", frozenset({"admin", "production", "stocks_finances"})),
    PermissionSpec(PRODUCTION_PLANNING_READ, "production_inventory", "Consulter le planning de fabrication, les capacités et la charge atelier", frozenset({"admin", "production", "commercial", "stocks_finances"})),
    PermissionSpec(PRODUCTION_PLANNING_MANAGE, "production_inventory", "Planifier les fournées, affecter les opérateurs, suivre les étapes et gérer la capacité", frozenset({"admin", "production"})),
)
