"""Permissions granulaires déclarées par le module catalog."""

from app.core.permissions import PermissionSpec

CATALOG_MANAGE = "catalog:manage"
MEDIA_UPLOAD = "catalog:media:upload"
MEDIA_DELETE = "catalog:media:delete"
MEDIA_DELIVERY_PROOF = "catalog:media:delivery_proof"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(CATALOG_MANAGE, "catalog", "Créer et modifier les catégories, produits et options", frozenset({"admin"})),
    PermissionSpec(MEDIA_UPLOAD, "catalog", "Téléverser des médias catalogue, galerie et promotions", frozenset({"admin"})),
    PermissionSpec(MEDIA_DELETE, "catalog", "Supprimer des fichiers médias enregistrés", frozenset({"admin"})),
    PermissionSpec(MEDIA_DELIVERY_PROOF, "catalog", "Téléverser une photo preuve de livraison", frozenset({"admin", "livreur"})),
)
