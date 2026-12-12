"""Registre des modules métier et contrôle d'activation à la carte.

Permet à chaque atelier d'activer ou de désactiver indépendamment des modules
optionnels (livraisons, parrainage, assistants, WhatsApp, suivi comportemental,
analytique ML, etc.) tout en préservant la cohérence des dépendances et en
exposant les capacités actives au frontend.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, HTTPException, status

from app.core.config import settings
from app.core.permissions import PermissionSpec, permission_registry


@dataclass(frozen=True)
class ModuleManifest:
    """Déclaration autonome d'un module métier du moteur backend."""

    name: str
    display_name: str
    description: str
    required: bool = False
    dependencies: tuple[str, ...] = ()
    openapi_tags: tuple[dict[str, str], ...] = ()
    permissions: tuple[PermissionSpec, ...] = ()
    routers: tuple[APIRouter, ...] = field(default_factory=tuple)


class ModuleRegistry:
    """Registre central des modules métier enregistrés dans le moteur."""

    def __init__(self) -> None:
        self._modules: dict[str, ModuleManifest] = {}

    def register(self, manifest: ModuleManifest) -> None:
        """Enregistre un module et déclare ses permissions dans le registre global."""
        self._modules[manifest.name] = manifest
        if manifest.permissions:
            permission_registry.register_many(manifest.permissions)

    def get(self, name: str) -> ModuleManifest | None:
        """Retourne le manifeste d'un module par son identifiant."""
        return self._modules.get(name)

    def all_manifests(self) -> list[ModuleManifest]:
        """Retourne tous les manifestes enregistrés dans leur ordre d'enregistrement."""
        return list(self._modules.values())

    def is_enabled(self, name: str) -> bool:
        """Indique si un module est actif compte tenu de la configuration et de ses dépendances."""
        manifest = self._modules.get(name)
        if manifest is None:
            return False
        if manifest.required:
            return True
        if name.lower() in settings.disabled_modules_set:
            return False
        return all(self.is_enabled(dep) for dep in manifest.dependencies)

    def list_public_capabilities(self) -> dict[str, Any]:
        """Construit la carte publique des modules et fonctionnalités actives pour le frontend."""
        modules_status: dict[str, bool] = {}
        active_modules: list[str] = []
        for manifest in self._modules.values():
            enabled = self.is_enabled(manifest.name)
            modules_status[manifest.name] = enabled
            if enabled:
                active_modules.append(manifest.name)
        return {
            "modules": modules_status,
            "active_modules": active_modules,
            "features": {
                "guest_checkout": bool(settings.FEATURE_GUEST_CHECKOUT and self.is_enabled("orders")),
                "whatsapp_cloud_api": bool(
                    settings.WHATSAPP_ENABLED and self.is_enabled("assistants_whatsapp")
                ),
            },
        }

    def list_admin_manifests(self) -> list[dict[str, Any]]:
        """Retourne la vue détaillée des modules (dépendances, permissions, statut) pour l'admin."""
        result: list[dict[str, Any]] = []
        for manifest in self._modules.values():
            result.append(
                {
                    "name": manifest.name,
                    "display_name": manifest.display_name,
                    "description": manifest.description,
                    "required": manifest.required,
                    "enabled": self.is_enabled(manifest.name),
                    "dependencies": list(manifest.dependencies),
                    "permissions": [p.code for p in manifest.permissions],
                    "openapi_tags": [tag["name"] for tag in manifest.openapi_tags],
                }
            )
        return result

    def get_openapi_tags(self) -> list[dict[str, str]]:
        """Agrège les métadonnées de tags OpenAPI déclarées par les modules."""
        seen: set[str] = set()
        tags: list[dict[str, str]] = []
        for manifest in self._modules.values():
            for tag in manifest.openapi_tags:
                tag_name = tag["name"]
                if tag_name not in seen:
                    seen.add(tag_name)
                    tags.append(tag)
        return tags


module_registry = ModuleRegistry()


def require_module(module_name: str) -> Callable[[], None]:
    """Dépendance FastAPI bloquant l'accès (404) si le module métier est désactivé."""

    def checker() -> None:
        if not module_registry.is_enabled(module_name):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Le module '{module_name}' est désactivé sur cet atelier",
            )

    return checker


def require_guest_checkout() -> None:
    """Dépendance FastAPI bloquant la commande invité (404) si l'option est désactivée."""
    if not settings.FEATURE_GUEST_CHECKOUT or not module_registry.is_enabled("orders"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="La commande sans compte est désactivée sur cet atelier",
        )

