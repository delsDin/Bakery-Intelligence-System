# Module `catalog` : Fonctionnalités actuelles

Ce document recense l'ensemble des fonctionnalités actuellement implémentées dans le module `backend/app/modules/catalog/` du projet Bakery Intelligence System.

## 1. Architecture et périmètre du module

* **Statut** : module obligatoire (`required=True`) déclaré dans [manifest.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/manifest.py).
* **Dépendance** : `core_auth` (authentification, rôles, permissions et journal d'audit `AuditLog`).
* **Composants principaux** :
  * [models.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/models.py) : modèles SQLAlchemy `Category`, `Product` et `ProductOption`.
  * [schemas.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/schemas.py) : schémas Pydantic de création, mise à jour et restitution, avec validation `validate_safe_image_url`.
  * [catalog_router.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/catalog_router.py) : endpoints REST pour catégories, produits, options et recommandations.
  * [media_router.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/media_router.py) : endpoints REST pour téléversement WebP, photos produits, preuves de livraison, galerie publique et médias privés.
  * [service.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/service.py) : pipeline de validation, redimensionnement et conversion WebP via Pillow, branché sur [storage_service.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/core/storage_service.py) (Cloudflare R2 + repli local).
  * [permissions.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/permissions.py) : 4 permissions RBAC granulaires.

## 2. Modèles de données et contraintes

### Table `categories` (`Category`)
* Champs : `id`, `name` (unique, max 120), `slug` (unique, max 140), `description`, `is_active` (défaut `True`), horodatages (`created_at`, `updated_at`).
* Relation : `products` (1 à N vers `Product`).

### Table `products` (`Product`)
* Champs : `id`, `category_id` (`FK categories.id`, `ondelete="RESTRICT"`), `name` (max 160), `slug` (unique, max 180), `description`, `image_url` (max 500), `base_price` (`Numeric(12, 2)`), `packaging_cost` (`Numeric(12, 2)`, défaut `0.00`), `min_prep_hours` (défaut `24`), `special_conditions`, `is_featured`, `is_new`, `is_available`, `is_active`, horodatages.
* Contraintes SQL (`CheckConstraint`) : `base_price >= 0`, `packaging_cost >= 0`, `min_prep_hours >= 0`.
* Relations : `category`, `options` (`ProductOption`, chargement `selectin`, cascade suppression), `recipe` (`Recipe` 1 à 1 du module `production_inventory`).

### Table `product_options` (`ProductOption`)
* Champs : `id`, `product_id` (`FK products.id`, `ondelete="CASCADE"`), `option_type` (ex. taille, parfum, décoration), `name`, `price_delta` (`Numeric(12, 2)`, défaut `0.00`), `is_active` (défaut `True`), horodatages.

## 3. Permissions RBAC déclarées

Définies dans [permissions.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/permissions.py) :
* `catalog:manage` (`admin`) : créer et modifier catégories, produits et options.
* `catalog:media:upload` (`admin`) : téléverser des images catalogue, galerie et promotions.
* `catalog:media:delete` (`admin`) : supprimer des fichiers médias enregistrés.
* `catalog:media:delivery_proof` (`admin`, `livreur`) : téléverser une photo preuve de livraison dans le dossier `proofs`.

## 4. Endpoints REST exposés

### Gestion des catégories (`catalog_router.py`)
* `GET /api/categories` (public) : liste paginée (`skip`, `limit <= 200`) triée par nom, filtrable par `active_only` (défaut `True`).
* `POST /api/categories` (`catalog:manage`) : création d'une catégorie avec vérification d'unicité sur `slug`.
* `PATCH /api/categories/{category_id}` (`catalog:manage`) : modification partielle (`name`, `description`, `is_active`).

### Gestion des produits et options (`catalog_router.py`)
* `GET /api/products` (public) : liste paginée des produits actifs (`is_active=True`), filtrable par `category_id`, `featured`, `is_new`, `available_only` (défaut `True`) et recherche textuelle `q` (`Product.name ILIKE`).
* `GET /api/products/{product_id}` (public) : fiche détaillée d'un produit actif avec ses options.
* `GET /api/products/{product_id}/recommendations` (public) : recommandations de produits complémentaires calculées par `ml_service.recommend_complementary_products`.
* `POST /api/products` (`catalog:manage`) : création d'un produit et de ses options initiales, contrôle de l'existence de la catégorie et de l'unicité du `slug`, journalisation dans `AuditLog`.
* `PATCH /api/products/{product_id}` (`catalog:manage`) : mise à jour partielle d'un produit avec suivi du changement de prix dans `AuditLog`.
* `POST /api/products/{product_id}/options` (`catalog:manage`) : ajout d'une option de personnalisation à un produit existant.

### Gestion des médias et de la galerie (`media_router.py`)
* `POST /api/media/upload` (`catalog:media:upload`) : téléversement d'une image dans un dossier autorisé (`products`, `gallery`, `promotions`, `proofs`), compression WebP et trace `AuditLog`.
* `POST /api/media/delivery-proof` (`catalog:media:delivery_proof`) : téléversement dédié aux livreurs et admins dans le dossier privé `proofs`.
* `POST /api/media/products/{product_id}/image` (`catalog:media:upload`) : upload WebP, mise à jour automatique de `product.image_url` et suppression automatique de l'ancienne image pour éviter les fichiers orphelins.
* `GET /api/media/gallery` (public) : liste paginée des réalisations dans le dossier `gallery`.
* `GET /api/media/private/{key:path}` (personnel authentifié `get_current_staff`) : proxy sécurisé servant les fichiers privés (`custom_orders/`, `proofs/`, `invoices/`) depuis le bucket privé Cloudflare R2 (ou disque local en dev).
* `DELETE /api/media/{folder}/{filename}` (`catalog:media:delete`) : suppression sécurisée d'une image WebP (validation regex `^[a-f0-9]{24}\.webp$`) avec trace `AuditLog`.

## 5. Traitement d'images et stockage Cloudflare R2

Implémenté dans [service.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/service.py) et [storage_service.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/core/storage_service.py) :
* Validation stricte des fichiers entrants : liste blanche MIME (`image/jpeg`, `image/png`, `image/webp`), rejet des fichiers vides, plafond de taille (`MAX_UPLOAD_SIZE_MB`, HTTP 413), décodage réel via Pillow.
* Normalisation automatique : correction d'orientation EXIF (`ImageOps.exif_transpose`), préservation de la transparence RGBA ou conversion RGB, redimensionnement proportionnel (`IMAGE_MAX_DIMENSION=1600`), conversion WebP (`IMAGE_WEBP_QUALITY`).
* Routage double bucket Cloudflare R2 :
  * Dossiers publics (`products`, `gallery`, `promotions`) -> bucket `bakery-media` (URL HTTPS directe `r2.dev`).
  * Dossier privé (`proofs`) -> bucket `bakery-private` (accès protégé `/api/media/private/proofs/...`).
  * Repli automatique sur `settings.MEDIA_DIR` (`/media/...`) lorsque `R2_ENABLED=false` (développement et tests).

## 6. Couverture de tests existante

* [test_media.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/tests/catalog/test_media.py) : upload, redimensionnement 2000x1000 vers 1600x800 WebP, galerie publique, suppression, mise à jour `product.image_url`, rejet MIME invalide / contenu corrompu / traversée de dossier / fichier trop volumineux.
* [test_cloudflare_r2_storage.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/tests/core/test_cloudflare_r2_storage.py) : upload produit vers `bakery-media`, accès protégé `/api/media/private/...` (`401` anonyme, `200` staff).
* [test_security_hardening.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/tests/core/test_security_hardening.py) : nettoyage de l'ancienne photo produit lors d'un remplacement.

