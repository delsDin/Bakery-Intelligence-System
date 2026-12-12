# Inventaire complet des fonctionnalités du module Catalogue (`catalog`)

Ce document recense de manière exhaustive **l'ensemble des fonctionnalités intégrées** dans le module `backend/app/modules/catalog/` ainsi que ses points d'intégration directs (stockage hybride Cloudflare R2 / local, sécurité statique dans `main.py`, rétention des preuves dans `retention.py`, migrations Alembic et sérialisation publique partagée avec `engagement`).

## 1. Architecture modulaire, manifeste et permissions RBAC

1. **Manifeste déclaratif obligatoire** (`backend/app/modules/catalog/manifest.py`) : module nommé `catalog` (*Catalogue Produits et Médias WebP*), marqué `required=True`, dépendant de `core_auth`, exposant 2 tags OpenAPI (`Catalogue` et `Médias et Galerie`) et 2 routeurs (`catalog_router` et `media_router`).
2. **Matrice de 4 permissions RBAC granulaires** (`backend/app/modules/catalog/permissions.py`) :
   * `catalog:manage` (`admin`) : créer, modifier et désactiver les catégories, produits et options de personnalisation, et consulter la vue back-office complète.
   * `catalog:media:upload` (`admin`) : téléverser des médias dans les dossiers publics (`gallery`, `products`, `promotions`) et gérer les photos des produits.
   * `catalog:media:delete` (`admin`) : supprimer des fichiers médias et des photos de galeries produits.
   * `catalog:media:delivery_proof` (`admin`, `livreur`) : téléverser une photo preuve de livraison dans le stockage privé `proofs/`.

## 2. Modèle de données SQLAlchemy, contraintes DB et migrations Alembic

3. **Table `categories` (`Category`)** :
   * Champs : `id`, `name` (`String(120)`, unique), `slug` (`String(140)`, unique), `description` (`Text`, nullable), `is_active` (`Boolean`, défaut `True`), horodatage `TimestampMixin` (`created_at`, `updated_at`).
   * **Index unique SQL fonctionnel insensible à la casse** : `uq_categories_name_lower` sur `lower(name)` (PostgreSQL et SQLite), empêchant atomiquement les doublons concurrents de type `Pâtisseries` / `pâtisseries`.
   * Relation `products` vers `Product`.
4. **Table `products` (`Product`)** :
   * Champs : `id`, `category_id` (`FK categories.id ON DELETE RESTRICT`), `name` (`String(160)`), `slug` (`String(180)`, unique), `description`, `image_url` (`String(500)`, nullable), `base_price` (`Numeric(12, 2)`), `packaging_cost` (`Numeric(12, 2)`, défaut `0.00`), `min_prep_hours` (`Integer`, défaut `24`), `special_conditions`, `is_featured`, `is_new`, `is_available`, `is_active`, horodatage `TimestampMixin`.
   * **Contraintes `CHECK` en base** : `base_price >= 0`, `packaging_cost >= 0`, `min_prep_hours >= 0`.
   * Relations : `category`, `options` (`lazy="selectin"`, `cascade="all, delete-orphan"`), `images` (`lazy="selectin"`, `cascade="all, delete-orphan"`, tri natif `ProductImage.is_primary.desc(), ProductImage.display_order, ProductImage.id`), `recipe` (`uselist=False`, `cascade="all, delete-orphan"`).
5. **Table `product_options` (`ProductOption`)** :
   * Champs : `id`, `product_id` (`FK products.id ON DELETE CASCADE`), `option_type` (`String(50)`), `name` (`String(120)`), `price_delta` (`Numeric(12, 2)`, défaut `0.00`), `is_active` (`Boolean`, défaut `True`), horodatage `TimestampMixin`.
   * **Contrainte `CHECK` en base** : `ck_product_options_price_delta_non_negative` (`price_delta >= 0`).
6. **Table `product_images` (`ProductImage`)** :
   * Champs : `id`, `product_id` (`FK products.id ON DELETE CASCADE`), `url` (`String(500)`), `alt_text` (`String(200)`, nullable), `display_order` (`Integer`, défaut `0`), `is_primary` (`Boolean`, défaut `False`), horodatage `TimestampMixin`.
   * **Contrainte `CHECK` en base** : `ck_product_images_display_order_non_negative` (`display_order >= 0`).
   * **Index unique partiel SQL** : `uq_product_images_one_primary` sur `product_id` filtré par `is_primary = true` (PostgreSQL) / `is_primary = 1` (SQLite), garantissant au maximum une seule photo principale par produit même sous requêtes concurrentes.
7. **Chaîne de migrations Alembic dédiées** (`backend/migrations/versions/`) :
   * `a8d4e1f92c10_product_option_price_delta_check.py` : contrainte `price_delta >= 0` sur `product_options` (avec normalisation préalable des valeurs négatives éventuelles).
   * `b9e5f2a81d22_product_images_table.py` : création de la table `product_images`, ses index et son index unique partiel `uq_product_images_one_primary`.
   * `c1f8b3e94a55_categories_lower_name_unique_index.py` : ajout de l'index unique fonctionnel `uq_categories_name_lower` sur `categories(lower(name))`.

## 3. Validation Pydantic et étanchéité des schémas (`schemas.py`)

8. **Validation stricte des slugs** : motif `^[a-z0-9]+(?:-[a-z0-9]+)*$` avec normalisation automatique en minuscules et suppression des espaces périphériques (`CategoryCreate`, `ProductCreate`).
9. **Nettoyage des chaînes non vides** : suppression des espaces périphériques et rejet des chaînes composées uniquement d'espaces (`_strip_non_empty`) sur les noms de catégories, produits, options et types d'options.
10. **Protection contre les `null` explicites sur les `PATCH`** : validateur `_reject_explicit_nulls` retournant `422 Unprocessable Entity` si un client envoie explicitement `null` sur un champ non nullable (`CategoryUpdate`, `ProductUpdate`, `ProductOptionUpdate`, `ProductImageUpdate`).
11. **Validation sécurisée des URLs d'images** : appel de `validate_safe_image_url()` (longueur max 500 caractères, refus des schémas dangereux tels que `javascript:` ou `data:`) sur `ProductCreate.image_url` et `ProductUpdate.image_url`.
12. **Séparation stricte entre schémas public et back-office** :
    * `ProductPublicOut` : exclut totalement `packaging_cost` et expose `ProductPublicOut.from_product()` qui filtre automatiquement les options sur `is_active == True` tout en incluant la galerie `images`.
    * `ProductOut(ProductPublicOut)` : réservé aux routes back-office protégées par `catalog:manage`, ajoutant `packaging_cost` et exposant toutes les options (actives et inactives).
13. **Découplage des schémas de lecture d'options** : `ProductOptionOut` hérite directement de `BaseModel` (sans rejouer les validateurs d'entrée stricts de `ProductOptionCreate`) afin de ne jamais provoquer d'erreur 500 lors de la sérialisation d'anciennes données.

## 4. Gestion complète des catégories (`catalog_router.py`)

14. **Listing public paginé des catégories** (`GET /api/categories`) : paramètres `active_only` (défaut `True`), `skip` (`>= 0`) et `limit` (`1..200`), tri alphabétique par `Category.name`.
15. **Création de catégorie** (`POST /api/categories`, `catalog:manage`) :
    * Vérification préalable de l'unicité du `slug` et du `name` insensible à la casse (`409 Conflict`).
    * Capture atomique de `IntegrityError` englobant `db.flush()` et `db.commit()` (`409 Conflict` même en cas d'insertions concurrentes).
    * Journalisation `create_category` dans `AuditLog`.
16. **Modification partielle de catégorie** (`PATCH /api/categories/{category_id}`, `catalog:manage`) :
    * Contrôle d'unicité insensible à la casse sur le nouveau `name` (en excluant la catégorie courante) + capture `IntegrityError` (`409`).
    * **Garde-fou contre la désactivation incohérente** : refuse (`409 Conflict`) de passer `is_active` à `false` tant qu'au moins un produit actif est rattaché à cette catégorie (`_assert_no_active_products_in_category`).
    * Journalisation `update_category` dans `AuditLog`.
17. **Suppression logique (soft delete) de catégorie** (`DELETE /api/categories/{category_id}`, `catalog:manage`) :
    * Bloquée (`409 Conflict`) si au moins un produit actif est encore rattaché, en indiquant le nombre exact de produits actifs bloquants.
    * Passe `is_active = False` sans détruire les liens historiques, avec journalisation `delete_category` dans `AuditLog`.

## 5. Consultation publique du catalogue et recommandations (`catalog_router.py`)

18. **Catalogue public filtré, trié et paginé** (`GET /api/products`, réponse `list[ProductPublicOut]`) :
    * Masque systématiquement `packaging_cost` et les options inactives.
    * Filtre automatiquement sur `Product.is_active == True` ET `Category.is_active == True` (défense en profondeur empêchant toute exposition d'un produit rattaché à une catégorie inactive).
    * Filtres combinables : `category_id`, `featured`, `is_new`, `available_only` (défaut `True`), recherche `q` multi-champs sur `Product.name` et `Product.description`.
    * **Échappement sécurisé des jokers SQL `LIKE`** : `_escape_like()` échappe `\`, `%` et `_` avec `ilike(pattern, escape="\\")` afin qu'une recherche `q=%` ou `q=_` corresponde littéralement aux caractères saisis.
    * **5 modes de tri** : `newest` (défaut, `id DESC`), `price_asc`, `price_desc`, `name_asc`, `featured`, tous stabilisés par `id DESC`.
    * Pagination bornée : `skip >= 0`, `limit` entre `1` et `200`.
    * Support optionnel `include_inactive=true` uniquement si un token Bearer personnel valide disposant de `catalog:manage` est fourni (`_get_optional_catalog_admin`, vérifiant `account_type="staff"`, `user.is_active`, `token_version` et permissions).
19. **Consultation publique d'un produit par ID** (`GET /api/products/{product_id}`, réponse `ProductPublicOut`) : retourne `404` si le produit n'existe pas, est inactif, ou si sa catégorie est inactive.
20. **Consultation publique SEO d'un produit par slug** (`GET /api/products/by-slug/{slug}`, réponse `ProductPublicOut`) : normalisation du slug en minuscules et filtrage strict sur `Product.is_active == True` et `Category.is_active == True`.
21. **Recommandations publiques de produits complémentaires** (`GET /api/products/{product_id}/recommendations`) : délègue au service ML (`ml_service.recommend_complementary_products`) avec `limit` borné entre `1` et `20`.

## 6. Administration back-office des produits et options (`catalog_router.py`)

22. **Listing back-office complet des produits** (`GET /api/catalog/admin/products`, `catalog:manage`, réponse `list[ProductOut]`) :
    * Retourne `packaging_cost`, toutes les options (actives et inactives), la galerie multi-photos `images`, et inclut les produits inactifs par défaut (`include_inactive=True`).
    * Réutilise la fonction factorisée `_apply_product_filters_and_sort()` (`category_id`, `q` échappé, `sort_by`, pagination `skip`/`limit`).
23. **Fiche détaillée d'édition admin d'un produit** (`GET /api/catalog/admin/products/{product_id}`, `catalog:manage`, réponse `ProductOut`) : donne accès même aux produits désactivés avec `packaging_cost`, options inactives et galerie complète.
24. **Création de produit et d'options initiales** (`POST /api/products`, `catalog:manage`) :
    * Vérifie que la catégorie existe (`404`) et qu'elle est active (`409`).
    * Vérifie l'unicité du `slug` et intercepte `IntegrityError` (`409 Conflict`) en cas de création concurrente.
    * Crée les `ProductOption` fournies dans la même transaction.
    * **Synchronisation immédiate de la galerie** : si `image_url` est renseigné à la création, crée automatiquement une ligne `ProductImage(is_primary=True, display_order=0)`.
    * Journalisation `create_product` dans `AuditLog`.
25. **Modification partielle de produit** (`PATCH /api/products/{product_id}`, `catalog:manage`) :
    * Si `category_id` est modifié : vérifie existence (`404`) et état actif (`409`) de la catégorie cible.
    * Si `is_active` passe à `true` : empêche (`409`) de réactiver un produit dont la catégorie est inactive.
    * **Synchronisation bidirectionnelle `image_url` / `product_images`** :
      * Si `image_url` passe à `null` : supprime la photo principale en base et promeut automatiquement la photo suivante de la galerie (`_sync_primary_image_for_product`), ou laisse `image_url=None` si la galerie est vide.
      * Si `image_url` est remplacé par une nouvelle URL : promeut la ligne existante correspondante, met à jour l'URL de la ligne principale existante, ou crée une nouvelle ligne principale.
    * Après `db.commit()`, supprime physiquement l'ancienne image produit gérée uniquement si elle n'est plus référencée par aucun produit ni aucune galerie (`_safe_delete_unreferenced_product_file`).
    * Journalisation `update_product` dans `AuditLog` (avec suivi de l'évolution du prix).
26. **Suppression logique (soft delete) de produit** (`DELETE /api/products/{product_id}`, `catalog:manage`) : passe `is_active=False` et `is_available=False` pour conserver l'intégrité des commandes historiques, avec journalisation `delete_product` dans `AuditLog`.
27. **CRUD complet des options de personnalisation (`ProductOption`)** :
    * `POST /api/products/{product_id}/options` (`catalog:manage`) : ajout d'une option avec contrôle d'existence du produit (`404`) et journalisation `create_product_option`.
    * `PATCH /api/products/{product_id}/options/{option_id}` (`catalog:manage`) : mise à jour partielle (`option_type`, `name`, `price_delta`, `is_active`), contrôle d'appartenance au produit (`404`) et journalisation `update_product_option`.
    * `DELETE /api/products/{product_id}/options/{option_id}` (`catalog:manage`) : suppression d'une option avec contrôle d'appartenance au produit (`404`) et journalisation `delete_product_option`.

## 7. Traitement d'images, compression WebP et sécurité médias (`service.py`)

28. **Contrôle strict des types MIME** : seuls `image/jpeg`, `image/png` et `image/webp` sont acceptés (`400` sinon).
29. **Lecture bornée anti-OOM** : lecture limitée à `max_upload_size_bytes + 1` (`MAX_UPLOAD_SIZE_MB`, 10 Mo par défaut) ; rejet immédiat des fichiers vides (`400`) et trop volumineux (`413 Content Too Large`).
30. **Protection anti-bombe de décompression Pillow** : limite globale `Image.MAX_IMAGE_PIXELS = 25_000_000`, contrôle explicite `img.width * img.height > 25_000_000` et capture de `Image.DecompressionBombError` (`400`).
31. **Décodage binaire réel et normalisation d'image** :
    * Rejet des faux fichiers images ou fichiers corrompus (`UnidentifiedImageError`, `OSError` -> `400`).
    * Correction automatique de l'orientation EXIF des photos smartphone (`ImageOps.exif_transpose`).
    * Préservation de la transparence (`RGBA`) ou conversion en `RGB`.
    * Redimensionnement proportionnel haute qualité (`Image.Resampling.LANCZOS`) borné par `IMAGE_MAX_DIMENSION` (1200 px par défaut).
    * Encodage WebP optimisé (`IMAGE_WEBP_QUALITY`, 82 par défaut, `method=6`).
32. **Exécution non bloquante hors event loop** : tout le pipeline Pillow + upload stockage s'exécute dans un thread dédié via `asyncio.to_thread(_encode_and_store_webp, ...)`.
33. **Nommage cryptographique et listes blanches de chemins** :
    * Génération aléatoire de noms `secrets.token_hex(12) + ".webp"` validés par `SAFE_FILENAME_PATTERN` (`^[a-f0-9]{24}\.webp$`).
    * Liste blanche globale des dossiers : `ALLOWED_FOLDERS = {"products", "gallery", "promotions", "proofs"}`.
    * Restriction des uploads publics génériques à `PUBLIC_UPLOAD_FOLDERS = {"products", "gallery", "promotions"}`.
34. **Vérification stricte d'appartenance avant suppression de fichier produit** : `extract_managed_product_filename(url)` impose que `storage_service.extract_key_from_url(url)` résolve exactement sur `products/{24-hex}.webp`, empêchant qu'une URL externe se terminant par un nom similaire ne déclenche la suppression d'un fichier local ou R2 légitime.
35. **Contrôle d'existence avant suppression (`image_exists`)** : interroge `storage_service.object_exists()` (`head_object` en mode R2, `is_file()` en local) afin de retourner `404` sur un objet inexistant avant toute modification en base.

## 8. Endpoints médias, multi-photos produits (0 à N) et galerie (`media_router.py`)

36. **Téléversement public générique** (`POST /api/media/upload`, `catalog:media:upload`) : enregistre une image WebP dans `gallery`, `products` ou `promotions`, journalise `upload_media` dans `AuditLog` et supprime automatiquement le fichier si le commit DB échoue (anti-orphelin).
37. **Téléversement sécurisé de preuve de livraison** (`POST /api/media/delivery-proof`, `catalog:media:delivery_proof`, rôles `admin` et `livreur`) : compresse en WebP et stocke dans l'espace privé `proofs/`, retourne toujours l'URL proxy protégée `/api/media/private/proofs/<hex>.webp`, avec rollback anti-orphelin et `AuditLog`.
38. **Téléversement de photo principale produit (endpoint mono-photo)** (`POST /api/media/products/{product_id}/image`, `catalog:media:upload`) :
    * Met à jour `Product.image_url` et synchronise la ligne principale dans `product_images`.
    * Gère les conflits concurrents (`IntegrityError` -> `409 Conflict`) et nettoie le fichier fraîchement uploadé en cas d'échec DB (anti-orphelin).
    * Après `db.commit()`, supprime physiquement toutes les anciennes URLs gérées obsolètes (`old_url` et `replaced_old_url` en cas de divergence antérieure) si elles ne sont plus référencées ailleurs.
39. **Galerie multi-photos optionnelle par produit (0, 1 ou N photos)** :
    * **Ajout de photo** (`POST /api/media/products/{product_id}/images`, `catalog:media:upload`) : accepte `alt_text` (max 200 car.), `display_order >= 0`, `is_primary` ; importe automatiquement une ancienne `Product.image_url` sans ligne `ProductImage` ; promeut automatiquement la première photo (ou si `is_primary=true`) en resynchronisant `Product.image_url` ; nettoie les fichiers orphelins en cas d'erreur et supprime l'ancienne photo non référencée après commit.
    * **Modification de photo** (`PATCH /api/media/products/{product_id}/images/{image_id}`, `catalog:media:upload`) : modifie `alt_text` (les espaces purs sont normalisés en `None`), `display_order` et `is_primary` ; passer `is_primary=true` désactive les autres photos principales et met à jour `Product.image_url` ; passer `is_primary=false` sur la photo principale promeut automatiquement la photo suivante (`prefer_other_than_id=image_id`) tout en maintenant la photo courante si elle est l'unique photo du produit.
    * **Suppression de photo** (`DELETE /api/media/products/{product_id}/images/{image_id}`, `catalog:media:delete`) : supprime la ligne en base, promeut automatiquement la photo suivante (ou passe `Product.image_url = None`), journalise `delete_product_image` dans `AuditLog`, commit la transaction, puis supprime le fichier physique uniquement après commit et s'il n'est plus référencé ailleurs.
40. **Galerie publique paginée** (`GET /api/media/gallery`) : retourne les réalisations du dossier `gallery` paginées (`skip >= 0`, `limit 1..200`), triées de la plus récente à la plus ancienne, avec la taille réelle en octets aussi bien sur disque local que sur Cloudflare R2.
41. **Suppression générique d'image par dossier et nom de fichier** (`DELETE /api/media/{folder}/{filename}`, `catalog:media:delete`) :
    * Valide le dossier (`ALLOWED_FOLDERS`), le format `SAFE_FILENAME_PATTERN` (`400`) et l'existence réelle de l'objet (`404`).
    * Si `folder == "products"` : identifie les lignes `ProductImage` et produits dont l'URL correspond réellement au fichier géré (`extract_managed_product_filename`), supprime les lignes de galerie concernées et resynchronise `Product.image_url` vers la photo suivante (ou `None`).
    * Journalise `delete_media` dans `AuditLog`, commit DB, puis exécute la suppression physique différée.

## 9. Stockage hybride Cloudflare R2, isolation privée et proxy RBAC

42. **Routage double bucket Cloudflare R2** (`backend/app/core/storage_service.py`) :
    * Bucket public (`R2_BUCKET_NAME`, ex. `bakery-media`) servi via `R2_PUBLIC_BASE_URL` pour `products/`, `gallery/`, `promotions/`.
    * Bucket privé (`R2_PRIVATE_BUCKET_NAME`, ex. `bakery-private`) sans accès public direct pour `proofs/`, `custom_orders/`, `invoices/`, `assistant_files/`.
    * **Politique *fail closed*** : `_resolve_bucket(private=True)` lève `RuntimeError` si `R2_PRIVATE_BUCKET_NAME` n'est pas configuré lorsque R2 est activé, empêchant toute fuite d'objet privé vers le bucket public.
    * **Pagination S3/R2 complète** : `_paginate_r2_objects()` suit systématiquement `IsTruncated` / `NextContinuationToken` pour `list_keys()` et `list_objects_meta()`.
    * **Vérification d'existence distante** : `object_exists()` utilise `client.head_object()` et interprète proprement les codes `404` / `NoSuchKey` / `NotFound`.
43. **Isolation stricte du stockage privé en mode local** : lorsque R2 est désactivé (développement/tests), les fichiers privés sont écrits dans `<MEDIA_DIR>_private/` (en dehors du répertoire public `MEDIA_DIR`) et retournent toujours l'URL protégée `/api/media/private/...`.
44. **Blocage explicite des préfixes privés sur le montage statique `/media`** (`_PublicMediaStaticFiles` dans `backend/app/main.py`) : refuse immédiatement avec `403 Forbidden` toute requête directe sur `/media/proofs/...`, `/media/custom_orders/...`, `/media/whatsapp_inbox/...` et `/media/invoices/...`, même si d'anciens fichiers locaux subsistent dans `MEDIA_DIR`.
45. **Proxy authentifié de fichiers privés avec RBAC par préfixe** (`GET /api/media/private/{key:path}` dans `media_router.py`) :
    * Authentification obligatoire du personnel actif (`get_current_staff`).
    * Contrôle RBAC strict par préfixe (`PRIVATE_MEDIA_RBAC`) :
      * `custom_orders/` : `admin`, `commercial`, `production`.
      * `proofs/` : `admin`, `commercial`, `livreur`.
      * `invoices/` : `admin`, `stocks_finances`, `commercial`.
      * Tout autre préfixe : `403 Forbidden`.
    * Normalisation anti path-traversal (`_clean_key`), détection du type MIME (`.webp`, `.png`, `.jpg`, `.jpeg`, `.pdf`) et en-tête `Cache-Control: private, max-age=300`.
46. **Purge automatique des preuves de livraison expirées** (`_cleanup_expired_delivery_proofs` dans `backend/app/core/retention.py`) : supprime les fichiers `.webp` expirés selon `RETENTION_DELIVERY_PROOFS_DAYS` dans `<MEDIA_DIR>_private/proofs` ainsi que dans l'ancien dossier `MEDIA_DIR/proofs` (avec support du mode `dry_run`).

## 10. Intégrations transverses, traçabilité et couverture de tests

47. **Confidentialité partagée avec les favoris clients** (`GET /api/engagement/favorites` dans `backend/app/modules/engagement/router.py`) : utilise `ProductPublicOut` et `ProductPublicOut.from_product()` afin de ne jamais exposer `packaging_cost` ni les options inactives aux clients.
48. **Intégration avec les autres modules métiers** :
    * `orders` : résolution des produits actifs et des options actives (`ProductOption.is_active`), préservation de l'historique des commandes via les suppressions logiques.
    * `assistants_whatsapp` : chargement du catalogue disponible/indisponible et de ses options pour le prompt LLM, envoi des photos catalogue sur WhatsApp et archivage des photos modèles sur mesure dans `custom_orders/`.
    * `analytics_ml` : calcul des produits complémentaires exposés sur `/api/products/{product_id}/recommendations`.
    * `production_inventory` : lien 1-1 `Product.recipe` vers les fiches recettes.
49. **Traçabilité complète (`AuditLog`)** : toutes les actions d'écriture du module (catégories, produits, options, uploads publics, preuves de livraison, photos produits, modifications de galerie, suppressions) créent une entrée d'audit rattachée à l'utilisateur staff acteur.
50. **Couverture de tests automatisés** :
    * `backend/tests/catalog/test_media.py` : upload WebP, compression, formats rejetés, lien automatique sur produit.
    * `backend/tests/catalog/test_catalog_crud_and_security.py` : CRUD complet catégories/produits/options, unicité SQL `lower(name)`, confidentialité `packaging_cost` (catalogue + favoris), catégories inactives, multi-photos optionnelles (0 à N, promotion, rétrogradation, synchro `PATCH`/`DELETE`), isolation `/media` vs `/api/media/private`, RBAC par préfixe, anti-orphelin sur échec commit, anti-suppression d'URLs externes, échappement jokers `LIKE`, mode Cloudflare R2 (`list_objects_meta`, `head_object`).
    * Tests transverses associés : `backend/tests/core/test_production_hardening.py` (permissions livreur `proofs/`) et `backend/tests/core/test_cloudflare_r2_storage.py` (double bucket, pagination R2, fail closed).

