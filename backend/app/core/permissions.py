"""Registre décentralisé des permissions granulaires déclarées par chaque module.

Chaque module métier déclare ses propres codes de permission et les rôles
cumulables autorisés par défaut. Le socle valide les accès sans centraliser
les règles d'autorisation dans un bloc monolithique.
"""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PermissionSpec:
    """Déclaration d'une permission métier appartenant à un module."""

    code: str
    module: str
    description: str
    default_roles: frozenset[str]


class PermissionRegistry:
    """Catalogue agrégé des permissions déclarées par l'ensemble des modules."""

    def __init__(self) -> None:
        self._specs: dict[str, PermissionSpec] = {}

    def register(self, spec: PermissionSpec) -> None:
        """Enregistre une permission métier (idempotent sur code identique)."""
        self._specs[spec.code] = spec

    def register_many(self, specs: tuple[PermissionSpec, ...] | list[PermissionSpec]) -> None:
        """Enregistre un lot de permissions déclarées par un module."""
        for spec in specs:
            self.register(spec)

    def get(self, code: str) -> PermissionSpec | None:
        """Retourne la spécification d'une permission par son code."""
        return self._specs.get(code)

    def has_permission(self, user_roles: set[str], permission_code: str) -> bool:
        """Vérifie si les rôles d'un membre du personnel accordent la permission demandée."""
        if "admin" in user_roles:
            return True
        spec = self._specs.get(permission_code)
        if spec is None:
            return False
        return bool(user_roles & set(spec.default_roles))

    def list_all(self) -> list[dict[str, Any]]:
        """Retourne toutes les permissions triées par module et par code."""
        ordered = sorted(self._specs.values(), key=lambda s: (s.module, s.code))
        return [
            {
                "code": spec.code,
                "module": spec.module,
                "description": spec.description,
                "default_roles": sorted(spec.default_roles),
            }
            for spec in ordered
        ]

    def list_for_module(self, module_name: str) -> list[dict[str, Any]]:
        """Retourne les permissions déclarées par un module donné."""
        return [item for item in self.list_all() if item["module"] == module_name]


permission_registry = PermissionRegistry()

