# Module `catalog` : Analyse backend, problèmes identifiés et plan d'améliorations

Ce document présente l'audit technique complet du module `backend/app/modules/catalog/` et les améliorations nécessaires pour le rendre 100 % fiable, sécurisé et complet en production (site vitrine, dashboard administrateur et intégration WhatsApp).

## 1. Problèmes P0 (Bugs critiques, erreurs HTTP 500 et failles de sécurité)

### 1.1 Crash HTTP 500 sur doublon de nom de catégorie
* **Constat** : dans [models.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/models.py#L25), `Category.name` porte une contrainte `unique=True`. Or, dans [catalog_router.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/catalog_router.py#L52-L76), `create_category` vérifie uniquement l'unicité de `slug` et `update_category` ne vérifie ni `name` ni l'unicité.
* **Impact** : créer ou renommer une catégorie avec un nom déjà utilisé lève une `IntegrityError` non gérée (HTTP 500).
* **Amélioration** : vérifier l'unicité de `Category.name` (insensible à la casse) dans `POST /api/categories` et `PATCH /api/categories/{category_id}` et retourner `HTTP 409 Conflict` avec un message clair.

### 1.2 Crash HTTP 500 sur `category_id` inexistant lors d'une mise à jour produit
* **Constat** : dans [catalog_router.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/catalog_router.py#L157-L183), `update_product` accepte un `category_id` dans `ProductUpdate` sans vérifier que la catégorie cible existe en base.
* **Impact** : `db.commit()` échoue avec une violation de clé étrangère (HTTP 500).
* **Amélioration** : contrôler `db.get(Category, payload.category_id)` avant mise à jour et retourner `HTTP 404 Not Found` si la catégorie n'existe pas.

### 1.3 `price_delta` négatif autorisé sur `ProductOption`
* **Constat** : dans [schemas.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/schemas.py#L28) et [models.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/models.py#L80), `price_delta` n'a aucune borne inférieure (`ge=0` absent).
* **Impact** : une erreur de saisie (ex. `-50000`) peut rendre le prix unitaire d'une commande négatif et faire échouer la contrainte `ck_order_items_unit_price_non_negative` lors de la validation de commande.
* **Amélioration** : imposer `price_delta: Decimal = Field(default=Decimal("0.00"), ge=0)` dans `ProductOptionCreate` et `ProductOptionUpdate` (et ajouter la contrainte SQL `price_delta >= 0` par migration Alembic).

### 1.4 Fuite du coût interne `packaging_cost` sur l'API publique
* **Constat** : [schemas.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/schemas.py#L87) inclut `packaging_cost` dans `ProductOut`, qui est retourné par les routes publiques `GET /api/products` et `GET /api/products/{product_id}`.
* **Impact** : tout visiteur ou concurrent peut lire le coût de revient emballage de chaque pâtisserie.
* **Amélioration** : créer un schéma public `ProductPublicOut` sans `packaging_cost` (et filtrant les options `is_active=True`) pour les routes publiques, et réserver `ProductOut` (complet avec `packaging_cost` et toutes les options) aux endpoints admin authentifiés (`POST`, `PATCH` ou `GET /api/products?include_inactive=true` réservé au personnel).

### 1.5 Absence de protection contre les bombes de décompression Pillow
* **Constat** : dans [service.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/service.py#L93-L117), `Image.open` ne borne pas `Image.MAX_IMAGE_PIXELS` et ne capture pas `Image.DecompressionBombError`.
* **Impact** : une image PNG malveillante de quelques centaines de kilo-octets peut se décompresser en plusieurs gigaoctets en RAM et provoquer un crash OOM du serveur.
* **Amélioration** : fixer une limite stricte (ex. `25_000_000` pixels), vérifier `img.width * img.height`, et capturer `Image.DecompressionBombError` pour retourner proprement `HTTP 400 Bad Request`.

### 1.6 Contrôle RBAC trop large sur `GET /api/media/private/{key:path}`
* **Constat** : dans [media_router.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/media_router.py#L149-L157), tout membre du personnel authentifié (`get_current_staff`) peut lire n'importe quel préfixe privé (`custom_orders/`, `proofs/`, `invoices/`).
* **Impact** : un compte `livreur` pourrait télécharger des factures (`invoices/`) ou des photos de commandes qui ne le concernent pas.
* **Amélioration** : appliquer une matrice RBAC par préfixe :
  * `invoices/` : `admin`, `stocks_finances`, `commercial`.
  * `custom_orders/` : `admin`, `commercial`, `production`.
  * `proofs/` : `admin`, `commercial`, `livreur`.

## 2. Problèmes P1 (Lacunes CRUD indispensables pour l'admin et le site vitrine)

### 2.1 Produits désactivés inaccessibles dans le back-office
* **Constat** : `GET /api/products` ([catalog_router.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/catalog_router.py#L91)) impose toujours `Product.is_active.is_(True)`.
* **Impact** : dès qu'un produit est désactivé (`is_active=False`), l'administrateur ne peut plus le lister pour le réactiver ou consulter son historique.
* **Amélioration** : ajouter un paramètre `include_inactive: bool = False` (pris en compte uniquement si l'appelant dispose de `catalog:manage`, ignoré pour le public) et ajouter `DELETE /api/products/{product_id}` (désactivation logique `is_active=False` + `AuditLog`).

### 2.2 CRUD incomplet sur les options de personnalisation (`ProductOption`)
* **Constat** : seul `POST /api/products/{product_id}/options` existe ([catalog_router.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/catalog_router.py#L186-L200)). De plus, les options `is_active=False` sont toujours renvoyées au public dans `Product.options`.
* **Impact** : impossible pour l'admin de corriger le prix d'une option, de la désactiver ou de la supprimer ; et une option désactivée reste visible sur la fiche produit publique.
* **Amélioration** :
  * Ajouter `PATCH /api/products/{product_id}/options/{option_id}` (`ProductOptionUpdate`) et `DELETE /api/products/{product_id}/options/{option_id}` avec journalisation `AuditLog`.
  * Filtrer les options inactives sur les routes publiques.

### 2.3 Validation du format `slug` et consultation par `slug`
* **Constat** : aucun contrôle de format sur `CategoryCreate.slug` et `ProductCreate.slug` (espaces, majuscules ou caractères spéciaux acceptés), et aucun endpoint `GET /api/products/by-slug/{slug}`.
* **Impact** : URLs vitrine cassées ou incohérentes, impossibilité pour le frontend de charger une page `/produit/tarte-citron` directement par son slug.
* **Amélioration** : valider `^[a-z0-9]+(?:-[a-z0-9]+)*$` (normalisation en minuscules/trim) et exposer `GET /api/products/by-slug/{slug}`.

### 2.4 Recherche produit limitée au nom et tri catalogue non configurable
* **Constat** : `GET /api/products` ([catalog_router.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/catalog_router.py#L100-L102)) ne cherche `q` que dans `Product.name` (pas dans `description`) et trie uniquement par `id DESC`.
* **Amélioration** : étendre `q` à `Product.name ILIKE` ou `Product.description ILIKE`, et ajouter un paramètre `sort_by` (`newest`, `price_asc`, `price_desc`, `name_asc`, `featured`).

### 2.5 AuditLog manquant sur catégories et options
* **Constat** : `create_category`, `update_category` et `add_product_option` n'enregistrent aucune entrée dans `AuditLog`.
* **Amélioration** : journaliser systématiquement toutes les opérations d'écriture (`create_category`, `update_category`, `delete_category`, `create_product_option`, `update_product_option`, `delete_product_option`).

## 3. Problèmes P2 (Cohérence médias R2 et finitions)

### 3.1 Galerie R2 : taille fichier à 0 et tri non chronologique
* **Constat** : dans [service.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/service.py#L165-L178), `list_folder_images` en mode R2 retourne `size_bytes: 0` et un tri alphabétique car `storage_service.list_keys()` ne renvoie que les clés.
* **Amélioration** : ajouter `list_objects_meta(prefix, private=False)` dans [storage_service.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/core/storage_service.py) exploitant `Size` et `LastModified` déjà retournés par `list_objects_v2`, puis trier par `LastModified` décroissant avec la vraie taille en octets.

### 3.2 Suppression d'une image encore référencée par un produit
* **Constat** : `DELETE /api/media/products/{filename}` ([media_router.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/catalog/media_router.py#L170-L188)) supprime le fichier sans nettoyer `Product.image_url` si un produit pointe encore dessus, laissant une image cassée sur le site.
* **Amélioration** : remettre `product.image_url = None` sur tout produit référençant l'image supprimée (dans la même transaction que l'`AuditLog`).

### 3.3 Nettoyage de `Product.image_url` si remplacé via `PATCH /api/products/{id}`
* **Constat** : seul `POST /api/media/products/{id}/image` supprime l'ancienne image ; un remplacement ou effacement via `PATCH /api/products/{id}` laisse l'ancien fichier orphelin.
* **Amélioration** : si `image_url` change via `PATCH /api/products/{id}` et que l'ancienne URL pointe vers un fichier WebP géré par le module (`products/<hex24>.webp`), nettoyer l'ancien fichier automatiquement.

### 3.4 Suppression d'une catégorie (soft delete sécurisé)
* **Constat** : aucun endpoint `DELETE /api/categories/{category_id}`.
* **Amélioration** : ajouter `DELETE /api/categories/{category_id}` qui désactive la catégorie (`is_active=False`) uniquement si aucun produit actif n'y est rattaché (sinon `HTTP 409 Conflict`).

## 4. Plan d'exécution recommandé

1. **Lot Catalog 1 (P0 Sécurité et stabilité)** : unicité `Category.name`, contrôle FK `category_id`, `price_delta >= 0`, `ProductPublicOut` sans `packaging_cost` + filtrage options actives, protection `DecompressionBombError`, RBAC par préfixe sur `/api/media/private/{key}`.
2. **Lot Catalog 2 (P1 CRUD complet)** : `PATCH`/`DELETE` options, `DELETE` produit et catégorie, `include_inactive` admin, `GET /api/products/by-slug/{slug}`, validation regex `slug`, recherche étendue + tri `sort_by`, et `AuditLog` complet.
3. **Lot Catalog 3 (P2 Médias R2)** : `list_objects_meta` dans `storage_service.py` (taille réelle et tri chronologique R2), nettoyage automatique de `Product.image_url` sur suppression/remplacement d'image.
4. **Tests et validation** : créer `backend/tests/catalog/test_catalog_crud_and_security.py` couvrant tous ces cas, vérifier `pytest` complet et `pyright` (0 erreur).

