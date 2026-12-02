"""Manifeste déclaratif du module socle core_auth."""

from app.core.modules import ModuleManifest
from app.modules.core_auth import (
    audit_router,
    auth_router,
    modules_router,
    settings_router,
    users_router,
)
from app.modules.core_auth.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="core_auth",
    display_name="Authentification, Personnel, Audit et Paramètres",
    description="Socle obligatoire gérant les sessions JWT, comptes personnel, rôles cumulables, audit, rétention, paramètres atelier et découverte des modules.",
    required=True,
    dependencies=(),
    openapi_tags=(
        {"name": "Authentification", "description": "Connexion staff et client, rotation JWT, révocation et réinitialisation de mot de passe."},
        {"name": "Personnel et Rôles", "description": "Administration des comptes personnel, rôles cumulables et catalogue des permissions."},
        {"name": "Journal d'audit", "description": "Traçabilité des opérations sensibles et exécution de la politique de conservation."},
        {"name": "Paramètres Atelier", "description": "Configuration publique et administrative de l'atelier."},
        {"name": "Modules et Capacités", "description": "Découverte dynamique des modules et options activés pour le frontend."},
    ),
    permissions=PERMISSIONS,
    routers=(
        auth_router.router,
        users_router.router,
        audit_router.router,
        settings_router.router,
        modules_router.router,
    ),
)
