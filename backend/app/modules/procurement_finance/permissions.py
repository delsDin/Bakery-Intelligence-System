"""Permissions granulaires déclarées par le module procurement_finance."""

from app.core.permissions import PermissionSpec

SUPPLIERS_MANAGE = "procurement_finance:suppliers:manage"
PURCHASES_MANAGE = "procurement_finance:purchases:manage"
EXPENSES_MANAGE = "procurement_finance:expenses:manage"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(SUPPLIERS_MANAGE, "procurement_finance", "Gérer les fiches fournisseurs", frozenset({"admin", "stocks_finances"})),
    PermissionSpec(PURCHASES_MANAGE, "procurement_finance", "Enregistrer les achats fournisseurs avec calcul CUMP", frozenset({"admin", "stocks_finances"})),
    PermissionSpec(EXPENSES_MANAGE, "procurement_finance", "Consulter et saisir les dépenses opérationnelles", frozenset({"admin", "stocks_finances"})),
)
