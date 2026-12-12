# Module `catalog` : Catalogue Produits et Médias WebP

## 1. Vue d'ensemble et périmètre

* **Type de module** : Obligatoire (`required=True`).
* **Dépendances** : `core_auth`.
* **Objectif** : Gérer le cycle de vie complet du catalogue pâtissier (catégories, produits, options de personnalisation, galerie multi-photos optionnelle de 0 à N photos par produit), exposer une API publique étanche (sans coûts internes ni options/catégories inactives) et fournir un pipeline sécurisé de compression WebP et de stockage hybride (Cloudflare R2 double bucket ou disque local isolé).
* **Permissions RBAC** (`permissions.py`) :
  * `catalog:manage` (`admin`) : CRUD catégories, produits, options et consultation back-office complète.
  * `catalog:media:upload` (`admin`) : téléversement dans `gallery`, `products`, `promotions` et gestion des photos produits.
  * `catalog:media:delete` (`admin`) : suppression de fichiers médias et photos de galerie produit.
  * `catalog:media:delivery_proof` (`admin`, `livreur`) : téléversement isolé de preuves photo de livraison dans `proofs/`.

## 2. Structure des fichiers du module

* `manifest.py` : déclaration du module obligatoire `catalog`, des 2 tags OpenAPI (`Catalogue`, `Médias et Galerie`), des permissions et des routeurs.
* `permissions.py` : définition des 4 permissions granulaires `catalog:*`.
* `models.py` : 4 modèles SQLAlchemy (`Category`, `Product`, `ProductOption`, `ProductImage`) avec contraintes `CHECK`, index unique fonctionnel `uq_categories_name_lower` et index unique partiel `uq_product_images_one_primary`.
* `schemas.py` : schémas Pydantic d'entrée/sortie (`Category*`, `ProductOption*`, `ProductCreate`, `ProductUpdate`, `ProductPublicOut`, `ProductOut`, `ProductImage*`), validation stricte des slugs, URLs sécurisées, rejet des `null` explicites sur `PATCH` (`422`) et sérialiseur public `ProductPublicOut.from_product()`.
* `catalog_router.py` : 15 endpoints REST pour catégories, catalogue public, back-office admin, options de personnalisation et recommandations complémentaires.
* `media_router.py` : 9 endpoints REST pour l'upload WebP, les preuves de livraison, les photos produits mono/multi-photos, la galerie publique, le proxy privé RBAC et la suppression sécurisée.
* `service.py` : pipeline Pillow non bloquant (`asyncio.to_thread`), protection anti-bombe de décompression, conversion WebP, validation de dossiers/noms de fichiers, contrôle strict d'appartenance `extract_managed_product_filename()` et vérification d'existence R2/local (`image_exists`).

## 3. Modèles de base de données et migrations

1. **`Category`** (`categories`) : `name`, `slug`, `description`, `is_active` + index unique SQL insensible à la casse `uq_categories_name_lower` sur `lower(name)`.
2. **`Product`** (`products`) : `category_id` (`ON DELETE RESTRICT`), `name`, `slug`, `description`, `image_url`, `base_price >= 0`, `packaging_cost >= 0`, `min_prep_hours >= 0`, `special_conditions`, `is_featured`, `is_new`, `is_available`, `is_active`.
3. **`ProductOption`** (`product_options`) : `product_id` (`ON DELETE CASCADE`), `option_type`, `name`, `price_delta >= 0`, `is_active`.
4. **`ProductImage`** (`product_images`) : `product_id` (`ON DELETE CASCADE`), `url`, `alt_text`, `display_order >= 0`, `is_primary` + index unique partiel `uq_product_images_one_primary` garantissant au plus une photo principale par produit.

Migrations Alembic associées (`backend/migrations/versions/`) :
* `a8d4e1f92c10_product_option_price_delta_check.py`
* `b9e5f2a81d22_product_images_table.py`
* `c1f8b3e94a55_categories_lower_name_unique_index.py`

## 4. Endpoints REST exposés

### Catégories (`/api/categories`)
* `GET /api/categories` : liste publique paginée (`active_only`, `skip`, `limit`).
* `POST /api/categories` : création admin (`409` sur doublon `slug` ou `lower(name)`).
* `PATCH /api/categories/{category_id}` : mise à jour partielle admin (`409` si désactivation avec produits actifs).
* `DELETE /api/categories/{category_id}` : désactivation logique (`409` si produits actifs rattachés).

### Catalogue public et recommandations (`/api/products`)
* `GET /api/products` : liste publique (`ProductPublicOut`, sans `packaging_cost` ni options inactives, filtrée sur `Product.is_active` et `Category.is_active`), recherche `q` sur `name`/`description` avec échappement des jokers `LIKE`, 5 tris (`newest`, `price_asc`, `price_desc`, `name_asc`, `featured`) et pagination.
* `GET /api/products/{product_id}` : détail public d'un produit actif dans une catégorie active.
* `GET /api/products/by-slug/{slug}` : détail public SEO par slug.
* `GET /api/products/{product_id}/recommendations` : produits complémentaires via `analytics_ml`.

### Administration produits et options
* `GET /api/catalog/admin/products` : liste complète back-office (`ProductOut` avec `packaging_cost`, options actives/inactives, produits inactifs et galerie `images`).
* `GET /api/catalog/admin/products/{product_id}` : fiche complète d'édition admin.
* `POST /api/products` : création produit + options initiales + création automatique de la ligne `ProductImage` principale si `image_url` est fourni (`409` si catégorie inactive ou slug concurrent).
* `PATCH /api/products/{product_id}` : mise à jour partielle avec contrôle d'état actif de catégorie, synchronisation `image_url` / `product_images` et nettoyage physique après commit.
* `DELETE /api/products/{product_id}` : suppression logique (`is_active=False`, `is_available=False`).
* `POST /api/products/{product_id}/options`, `PATCH /api/products/{product_id}/options/{option_id}`, `DELETE /api/products/{product_id}/options/{option_id}` : CRUD complet des options.

### Médias, multi-photos et fichiers privés (`/api/media`)
* `POST /api/media/upload` : upload WebP dans un dossier public (`gallery`, `products`, `promotions`).
* `POST /api/media/delivery-proof` : upload WebP isolé des preuves de livraison dans `proofs/` (`admin`, `livreur`).
* `POST /api/media/products/{product_id}/image` : upload mono-photo synchronisé avec `Product.image_url` et `product_images`.
* `POST /api/media/products/{product_id}/images` : ajout de photo en galerie multi-photos (0 à N photos, `alt_text`, `display_order`, `is_primary`).
* `PATCH /api/media/products/{product_id}/images/{image_id}` : modification ordre, texte alternatif, promotion ou rétrogradation de la photo principale.
* `DELETE /api/media/products/{product_id}/images/{image_id}` : suppression en base, promotion de la photo suivante, puis suppression physique après commit.
* `GET /api/media/gallery` : galerie publique paginée des réalisations (`gallery/`).
* `GET /api/media/private/{key:path}` : proxy authentifié par matrice RBAC (`custom_orders/`, `proofs/`, `invoices/`).
* `DELETE /api/media/{folder}/{filename}` : vérification d'existence (`head_object` R2 ou disque), nettoyage des références produit, commit DB puis suppression physique.

## 5. Règles métier et sécurité clés

* **Confidentialité stricte** : `packaging_cost` et les options inactives ne sont jamais exposés sur les routes publiques ni sur `GET /api/engagement/favorites`.
* **Validation et compression WebP** : formats autorisés `JPEG`, `PNG`, `WebP`, lecture bornée anti-OOM (`MAX_UPLOAD_SIZE_MB`), limite anti-bombe Pillow `25_000_000` pixels, correction EXIF, redimensionnement LANCZOS (`IMAGE_MAX_DIMENSION`), compression WebP (`IMAGE_WEBP_QUALITY`), exécution hors event loop (`asyncio.to_thread`).
* **Anti-orphelins et suppression différée** : tout échec de commit DB après upload déclenche `db.rollback()` et supprime le fichier fraîchement uploadé ; toute suppression physique d'un fichier existant n'intervient qu'après `db.commit()` et contrôle strict `extract_managed_product_filename()`.
* **Stockage hybride R2 / local** : double bucket Cloudflare R2 *fail closed* (`R2_BUCKET_NAME` public et `R2_PRIVATE_BUCKET_NAME` privé) ; en local, les fichiers privés sont isolés dans `<MEDIA_DIR>_private/` et le montage statique `/media` bloque explicitement (`403`) les préfixes privés (`proofs`, `custom_orders`, `whatsapp_inbox`, `invoices`).
* **Traçabilité** : chaque mutation catalogue ou média est journalisée dans `AuditLog`.

## 6. Variables d'environnement principales

* **Images locales et compression** : `MEDIA_DIR`, `MEDIA_URL_PREFIX` (`/media`), `MAX_UPLOAD_SIZE_MB` (`10`), `IMAGE_MAX_DIMENSION` (`1200`), `IMAGE_WEBP_QUALITY` (`82`), `RETENTION_DELIVERY_PROOFS_DAYS`.
* **Cloudflare R2** : `R2_ENABLED`, `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET_NAME` (`bakery-media`), `R2_PRIVATE_BUCKET_NAME` (`bakery-private`), `R2_PUBLIC_BASE_URL`.

## 7. Tests et documentation

```bash
cd backend
.venv/bin/pytest -q tests/catalog/ tests/core/test_production_hardening.py tests/core/test_cloudflare_r2_storage.py
```

* Suites de tests : `backend/tests/catalog/test_media.py`, `backend/tests/catalog/test_catalog_crud_and_security.py`.
* Inventaire détaillé : `documentation/modules/inventaires/catalog.md`.
