"""Manifeste déclaratif du module catalogue et médias."""

from app.core.modules import ModuleManifest
from app.modules.catalog import catalog_router, media_router
from app.modules.catalog.permissions import PERMISSIONS

MANIFEST = ModuleManifest(
    name="catalog",
    display_name="Catalogue Produits et Médias WebP",
    description="Gestion des catégories, produits, options de personnalisation, compression d'images WebP et galerie publique.",
    required=True,
    dependencies=("core_auth",),
    openapi_tags=(
        {"name": "Catalogue", "description": "Catégories, produits, options de personnalisation et recommandations complémentaires."},
        {"name": "Médias et Galerie", "description": "Téléversement WebP sécurisé, photos produits, preuves livraison et galerie."},
    ),
    permissions=PERMISSIONS,
    routers=(catalog_router.router, media_router.router),
)
