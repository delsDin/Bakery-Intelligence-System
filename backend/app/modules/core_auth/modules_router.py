"""Routeur de découverte et supervision des modules activés sur l'atelier."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.deps import require_permission
from app.core.modules import module_registry
from app.models import User
from app.modules.core_auth.permissions import CORE_MODULES_READ

router = APIRouter(prefix="/api/modules", tags=["Modules et Capacités"])


class ModulesCapabilitiesOut(BaseModel):
    """Carte publique des modules et options activés pour le frontend."""

    modules: dict[str, bool]
    active_modules: list[str]
    features: dict[str, bool]


class ModuleManifestOut(BaseModel):
    """Vue détaillée d'un module métier enregistrée dans le moteur."""

    name: str
    display_name: str
    description: str
    required: bool
    enabled: bool
    dependencies: list[str]
    permissions: list[str]
    openapi_tags: list[str]


@router.get("", response_model=ModulesCapabilitiesOut)
def list_active_modules():
    """Retourne la carte publique des modules et options actifs pour le frontend."""
    return module_registry.list_public_capabilities()


@router.get("/manifest", response_model=list[ModuleManifestOut])
def list_modules_manifest(
    _: User = Depends(require_permission(CORE_MODULES_READ)),
):
    """Retourne les manifestes détaillés (dépendances, permissions, statut) pour l'admin."""
    return module_registry.list_admin_manifests()
