"""Permissions granulaires déclarées par le module payments."""

from app.core.permissions import PermissionSpec

PAYMENTS_READ = "payments:read"
PAYMENTS_RECORD = "payments:record"
PAYMENTS_UPDATE = "payments:update"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(PAYMENTS_READ, "payments", "Consulter l'historique des paiements", frozenset({"admin", "commercial", "stocks_finances"})),
    PermissionSpec(PAYMENTS_RECORD, "payments", "Enregistrer un paiement espèces ou Mobile Money", frozenset({"admin", "commercial", "stocks_finances"})),
    PermissionSpec(PAYMENTS_UPDATE, "payments", "Valider, rejeter ou annuler un paiement", frozenset({"admin", "commercial", "stocks_finances"})),
)
