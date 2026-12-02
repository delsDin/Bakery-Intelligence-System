"""Routeur de découverte et supervision des modules activés sur l'atelier."""

from fastapi import APIRouter, Depends

from app.api.deps import require_permission
from app.core.modules import module_registry
from app.models import User
from app.modules.core_auth.permissions import CORE_MODULES_READ

router = APIRouter(prefix="/api/modules", tags=["Modules et Capacités"])


@router.get("")
def list_active_modules():
    """Retourne la carte publique des modules et options actifs pour le frontend."""
    return module_registry.list_public_capabilities()


@router.get("/manifest")
def list_modules_manifest(
    _: User = Depends(require_permission(CORE_MODULES_READ)),
):
    """Retourne les manifestes détaillés (dépendances, permissions, statut) pour l'admin."""
    return module_registry.list_admin_manifests()
