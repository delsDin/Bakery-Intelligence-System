"""Permissions granulaires déclarées par le module socle core_auth."""

from app.core.permissions import PermissionSpec

CORE_USERS_MANAGE = "core_auth:users:manage"
CORE_AUDIT_READ = "core_auth:audit:read"
CORE_RETENTION_RUN = "core_auth:retention:run"
CORE_SETTINGS_MANAGE = "core_auth:settings:manage"
CORE_MODULES_READ = "core_auth:modules:read"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(CORE_USERS_MANAGE, "core_auth", "Créer et gérer les comptes personnel et rôles", frozenset({"admin"})),
    PermissionSpec(CORE_AUDIT_READ, "core_auth", "Consulter le journal d'audit de sécurité", frozenset({"admin"})),
    PermissionSpec(CORE_RETENTION_RUN, "core_auth", "Exécuter la politique de conservation des données", frozenset({"admin"})),
    PermissionSpec(CORE_SETTINGS_MANAGE, "core_auth", "Consulter et modifier les paramètres globaux de l'atelier", frozenset({"admin"})),
    PermissionSpec(CORE_MODULES_READ, "core_auth", "Inspecter les manifestes détaillés des modules actifs", frozenset({"admin"})),
)
