# Inventaire complet des fonctionnalités du module Promotions (`promotions`)

Ce document recense de manière exhaustive **l'ensemble des fonctionnalités intégrées** dans le module `backend/app/modules/promotions/` ainsi que ses points d'intégration directs (`catalog`, `orders`, `referrals`, `tracking`, `assistants_whatsapp`, `core/rate_limit`, `core/storage_service`).

## 1. Architecture modulaire, manifeste et permissions RBAC

1. **Manifeste déclaratif optionnel** (`backend/app/modules/promotions/manifest.py`) : module nommé `promotions`, marqué `required=False`, dépendant de `catalog` et `orders`, exposant le tag OpenAPI `Promotions`, 1 routeur (`promotions_router`) et 2 permissions granulaires.
2. **Garde globale d'activation de module** (`router.py`) : toutes les routes de `/api/promotions` portent `dependencies=[Depends(require_module("promotions"))]` (renvoie `404` si le module est désactivé via `DISABLED_MODULES`). Les assistants client et WhatsApp conditionnent également leur lecture des offres actives à `module_registry.is_enabled("promotions")`.
3. **Matrice de 2 permissions RBAC granulaires** (`backend/app/modules/promotions/permissions.py`) :
   * `promotions:manage` (`admin`) : créer, modifier et supprimer les campagnes promotionnelles.
   * `promotions:stats` (`admin`, `commercial`, `stocks_finances`) : lister l'inventaire back-office (`/admin`), consulter le détail (`/{promotion_id}`) et lire les statistiques commerciales (`/{promotion_id}/stats`).
4. **Découplage vis-à-vis du module optionnel `tracking`** (`service.py`) : l'enregistrement de `BehaviorEventType.PROMO_LINK_VISIT` dans `resolve_promotion_link_details` est conditionné par `module_registry.is_enabled("tracking")`.

## 2. Modèle de données SQLAlchemy, contraintes DB et migrations Alembic

5. **Énumération `DiscountType`** (`models.py`) : `percentage` (réduction en pourcentage) et `fixed` (montant forfaitaire en devise).
6. **Table `promotions` (`Promotion`)** (`models.py`) :
   * Identifiants et métadonnées : `id`, `name` (`String(150)`, non nul), `code` (`String(50)`, unique, nullable, indexé), `share_token` (`String(64)`, unique, nullable, indexé), `description` (`Text`, nullable), `image_url` (`String(500)`, nullable).
   * Règles financières et validité : `discount_type` (`Enum(DiscountType, native_enum=False)`), `discount_value` (`Numeric(12, 2)`), `min_order_amount` (`Numeric(12, 2)`, défaut `0.00`), `start_date` (`DateTime(timezone=True)`), `end_date` (`DateTime(timezone=True)`), `max_uses` (`Integer`, nullable), `current_uses` (`Integer`, défaut `0`).
   * Visibilité et état : `is_active` (`Boolean`, défaut `True`), `is_public` (`Boolean`, défaut `True`, `server_default=true()`, indexé), horodatage `TimestampMixin`.
   * 4 contraintes `CheckConstraint` : `discount_value > 0`, `min_order_amount >= 0`, `current_uses >= 0`, `end_date > start_date`.
   * Index unique fonctionnel partiel insensible à la casse : `uq_promotions_code_lower` sur `lower(code)` avec prédicat `code IS NOT NULL` (compatible PostgreSQL et SQLite).
   * Relation `products` (`lazy="selectin"`, `cascade="all, delete-orphan"`) et propriété calculée `eligible_product_ids` retournant les identifiants uniques des produits ciblés dans leur ordre.
7. **Table `promotion_products` (`PromotionProduct`)** (`models.py`) :
   * Colonnes : `id`, `promotion_id` (`FK promotions.id ON DELETE CASCADE`, indexée), `product_id` (`FK products.id ON DELETE CASCADE`, indexée).
   * Contrainte d'unicité `uq_promotion_products_pair` sur `(promotion_id, product_id)` empêchant tout doublon de ciblage.
8. **Migrations Alembic associées** (`backend/migrations/versions/`) :
   * `a2032dece385_initial_schema_with_constraints.py` : création initiale des tables `promotions` et `promotion_products` avec contraintes `CHECK`.
   * `4e8b2c1a9f01_behavior_tracking_guest_orders_promo_links.py` : ajout de `share_token` unique et indexé sur `promotions`.
   * `c2e4f8a19b37_promotion_is_public_visibility.py` : ajout de la colonne `is_public` et de son index via `batch_alter_table`, avec bascule automatique des coupons `PARRAIN-%` existants à `False`.
   * `d4f6a9b28e13_promotion_code_case_insensitive_and_product_unique.py` : déduplication des couples `promotion_products`, ajout de `uq_promotion_products_pair`, normalisation en majuscules des `code` existants avec gestion des collisions, et création de `uq_promotions_code_lower`.

## 3. Validation Pydantic, normalisation UTC et bornes PostgreSQL

9. **Normalisation et bornes sur `PromotionCreate` et `PromotionUpdate`** (`schemas.py`) :
   * Normalisation UTC (`normalize_utc_datetime`) de `start_date` et `end_date` sur toutes les entrées naïves ou localisées, prévenant toute `TypeError` lors des comparaisons temporelles.
   * Nettoyage `.strip()` obligatoire sur `name` (minimum 2 caractères utiles, maximum 150), normalisation `.strip().upper()` sur `code` (maximum 50, chaînes blanches converties en `None`), `.strip()` sur `share_token` (`4..64`, chaînes blanches converties en `None`) et `description` (maximum 2000).
   * Validation sécurisée de `image_url` (`max_length=500`) par `validate_safe_image_url` (rejette `javascript:`, `data:`, `file:`, traversées `..`).
   * Bornes numériques compatibles PostgreSQL `Numeric(12, 2)` et anti-DoS : `discount_value` (`> 0`, `<= 10 000 000.00`), `min_order_amount` (`0..10 000 000.00`), `max_uses` (`1..1 000 000`), `product_ids` (`max_length=200`, entiers strictement positifs dédupliqués).
   * Vérification de cohérence : `end_date > start_date` et plafond `discount_value <= 100` lorsque `discount_type == percentage`.
   * Rejet explicite (`422`) des valeurs `null` envoyées sur les champs non nullables de `PromotionUpdate` (`name`, `discount_type`, `discount_value`, `min_order_amount`, `start_date`, `end_date`, `is_active`, `is_public`, `product_ids`), tout en permettant de réinitialiser à `null` les champs optionnels (`code`, `share_token`, `description`, `image_url`, `max_uses`).
10. **Bornes sur la simulation panier (`PromotionValidateItem`, `PromotionValidateRequest`)** (`schemas.py`) :
    * `product_id > 0`, `quantity` (`1..500`), `option_ids` (`max_length=20`, entiers positifs dédupliqués).
    * `promotion_code <= 50`, `promotion_link_token <= 64`, `items` (`1..50` lignes).
11. **Séparation stricte des schémas de réponse** (`schemas.py`) :
    * `PromotionPublicOut` : vue vitrine exposant `id`, `name`, `code`, `share_token`, `description`, `image_url`, `discount_type`, `discount_value`, `min_order_amount`, `start_date`, `end_date`, `eligible_product_ids` sans exposer `current_uses`, `max_uses`, `is_active` ni `is_public`.
    * `PromotionOut` : vue back-office complète incluant `max_uses`, `current_uses`, `is_active`, `is_public`, `image_url` et `eligible_product_ids`.
    * `PromotionLinkOut` : vue publique d'un lien résolu enrichie de `image_url`, `eligible_product_ids` et `share_path`.
    * `PromotionValidateOut` : résultat détaillé de simulation (`valid`, identité promo, `subtotal_amount`, `discount_amount`, `total_after_discount` en `Decimal`).
    * `PromotionStatsOut` : statistiques commerciales typées en `Decimal` (`orders_count`, `total_sales`, `total_discount_given`, `estimated_gross_margin`).

## 4. Vitrine publique, confidentialité et limitation de débit

12. **Liste publique filtrée** (`GET /api/promotions`) :
    * Retourne uniquement les campagnes vérifiant simultanément `is_public=True`, `is_active=True`, `start_date <= now <= end_date` et `max_uses IS NULL OR current_uses < max_uses`.
    * Pagination bornée (`skip >= 0`, `limit 1..200`), tri par `id DESC`, en-tête `X-Total-Count`.
13. **Protection des coupons personnels et des assistants** (`referrals/service.py`, `assistants_whatsapp/assistant_service.py`, `assistants_whatsapp/llm_orchestrator.py`) :
    * Les récompenses parrainage (`PARRAIN-*`) sont créées avec `is_public=False`.
    * Les assistants client et WhatsApp filtrent systématiquement sur `Promotion.is_public.is_(True)` et le quota disponible (`max_uses IS NULL OR current_uses < max_uses`), empêchant toute fuite de coupon individuel.
14. **Limitation de débit publique anti-énumération** (`app/core/rate_limit.py`, `router.py`) :
    * `promotion_public_rate_limiter` (`SlidingWindowRateLimiter`, 30 requêtes / 60 s par IP) appliqué sur `GET /api/promotions/link/{token_or_code}` et `POST /api/promotions/validate`.
    * Résolution d'IP via `get_client_ip(request)` respectant `TRUSTED_PROXY_HOSTS` (impossible à contourner par falsification d'en-tête `X-Forwarded-For`).
15. **Résolution publique de lien promotionnel et suivi dédupliqué** (`GET /api/promotions/link/{token_or_code}`) :
    * Paramètre de chemin `token_or_code` borné (`1..64` caractères), recherche par `share_token` exact ou `code` insensible à la casse (`func.lower(Promotion.code)`), contrôle de statut actif (`404`), période de validité (`400`) et quota (`400`).
    * Lorsque `tracking` est actif et `session_id` renseigné, enregistre un événement `BehaviorEventType.PROMO_LINK_VISIT` (lié au client connecté si authentifié) avec déduplication sur fenêtre glissante de 60 secondes pour un même couple `(session_id, promotion_id)`.

## 5. Simulation de panier alignée sur le moteur de commande

16. **Validation panier complète** (`POST /api/promotions/validate`, `service.py`) :
    * Résolution insensible à la casse du `promotion_code` ou `promotion_link_token`.
    * Chargement groupé des produits avec `selectinload(Product.category)` (1 requête) et chargement groupé des `ProductOption` actives (1 requête) pour éviter tout problème N+1.
    * Vérification stricte de disponibilité : rejette en `404` tout produit inexistant, inactif, indisponible ou rattaché à une catégorie inactive (`product.category.is_active == False`).
    * Prise en charge des options de personnalisation `option_ids` : contrôle d'appartenance au produit et d'état actif (`400`), contrôle d'exclusivité par `option_type` normalisé (`400`) et addition de `price_delta` au prix unitaire.
    * Contrôle du seuil `min_order_amount` sur le sous-total complet (`400`), restriction éventuelle au sous-total des produits ciblés `promo.products` (`400` si aucun article éligible), et rejet (`400`) si `eligible_subtotal <= 0`.
    * Calcul arrondi au centime avec plafonnement de toute remise (`percentage` comme `fixed`) à `eligible_subtotal`, garantissant `total_after_discount >= 0.00` et une parité exacte avec `orders/service.py`.

## 6. Gestion back-office, intégrité post-usage, nettoyage média et statistiques SQL

17. **Inventaire back-office et recherche** (`GET /api/promotions/admin`, `promotions:stats`) :
    * Retourne toutes les campagnes (actives, inactives, publiques, privées, futures, expirées, épuisées) avec pagination bornée et `X-Total-Count`.
    * Filtres cumulables : `active_only`, `is_public` et recherche textuelle insensible à la casse `q` sur `name`, `code` et `description` avec échappement SQL `LIKE` (`%`, `_`, `\`).
18. **Consultation détail back-office** (`GET /api/promotions/{promotion_id}`, `promotions:stats`) :
    * Retourne la fiche complète `PromotionOut` ou `404` si inexistante.
19. **Création contrôlée** (`POST /api/promotions`, `promotions:manage`) :
    * Vérifie l'unicité insensible à la casse de `code` (`409`), génère un `share_token` aléatoire sûr (`secrets.token_urlsafe(12)`) si omis et vérifie son unicité (`409`).
    * Valide l'existence de tous les `product_ids` en une seule requête (`404` si un identifiant est absent).
    * Capture toute `IntegrityError` concurrente avec `rollback` et réponse `409 Conflict` ; journalise `create_promotion` dans `AuditLog`.
20. **Mise à jour partielle et verrouillage après première utilisation** (`PATCH /api/promotions/{promotion_id}`, `promotions:manage`) :
    * Verrou SQL `.with_for_update()` sur la ligne `promotions` pour éliminer toute course concurrente (`TOCTOU`) avec une création de commande.
    * Autorise la modification de `code`, `share_token`, `discount_type` et `discount_value` tant que `current_uses == 0` et qu'aucune commande en base ne référence la promotion ; renvoie `409 Conflict` après la première utilisation.
    * Refuse (`400`) toute mise à jour qui supprimerait simultanément `code` et `share_token` (une promotion doit conserver au moins un identifiant applicable).
    * Vérifie l'unicité de `code` (insensible à la casse) et `share_token` hors promotion courante (`409`), la règle `percentage <= 100` sur la combinaison finale (`400`), la cohérence UTC `end_date > start_date` (`400`) et `max_uses >= current_uses` (`400`).
    * Synchronise `promo.products` par différentiel après vérification d'existence (`404`) pour éviter les conflits d'unicité ORM, journalise `update_promotion` dans `AuditLog`, et capture `IntegrityError` (`409`).
21. **Suppression sécurisée** (`DELETE /api/promotions/{promotion_id}`, `promotions:manage`) :
    * Verrou SQL `.with_for_update()`, autorisée uniquement si la promotion n'a jamais été utilisée ni liée à une commande (`409 Conflict` sinon, invitant à la désactivation via `is_active=false`).
    * Détache explicitement les événements `UserBehaviorEvent.promotion_id` (`NULL`), supprime la campagne (et ses lignes `promotion_products` en cascade), enregistre `delete_promotion` dans `AuditLog`, et retourne `204 No Content`.
22. **Nettoyage sûr des bannières orphelines** (`service.py`) :
    * Après commit d'un `PATCH` remplaçant/effaçant `image_url` ou d'un `DELETE`, extrait le nom WebP uniquement si l'URL correspond à un fichier géré `promotions/<16..32 hex>.webp`.
    * Vérifie qu'aucune autre ligne `Promotion` en base ne référence cette URL avant d'appeler `storage_service.delete_object("promotions/<fichier>", private=False)` (compatible stockage local et Cloudflare R2).
23. **Statistiques commerciales par agrégation SQL directe** (`GET /api/promotions/{promotion_id}/stats`, `promotions:stats`) :
    * Exclut les commandes `annulee` et `refusee` (`OrderStatus.CANCELLED`, `OrderStatus.REFUSED`).
    * Exécute deux requêtes SQL agrégées (`COUNT(Order.id)`, `SUM(Order.total_amount)`, `SUM(Order.discount_amount)`, `SUM(Order.subtotal_amount - Order.discount_amount)`, et `SUM(OrderItem.unit_cost_snapshot * OrderItem.quantity)` sur jointure `OrderItem`/`Order`) sans charger les commandes en mémoire Python.
    * Retourne `total_sales`, `total_discount_given` et `estimated_gross_margin` (revenu hors livraison moins coût de fabrication) en `Decimal` arrondi à `0.01`.

## 7. Couverture automatisée et qualité

24. **Suites de tests dédiées** (`backend/tests/promotions/`) :
    * `test_promotions_security.py` : visibilité publique vs privée, confidentialité des coupons `PARRAIN-*` (vitrine et assistant), RBAC `/admin`, rate-limiting IP anti-usurpation `X-Forwarded-For`, garde `tracking` désactivé.
    * `test_promotions_integrity_and_validation.py` : normalisation UTC et rejet des `null` explicites, unicité insensible à la casse, ciblage produit dédupliqué, parité exacte avec `POST /api/orders/customer` (casse, `option_ids`, exclusivité `option_type`, catégorie inactive, plafond pourcentage), bornes PostgreSQL et cas limites (`IntegrityError`, quotas, filtres).
    * `test_promotions_management_and_stats.py` : `GET /{id}`, filtre `q` échappé, édition financière avant/après usage, `DELETE /{id}`, nettoyage de bannières orphelines et partagées, déduplication 60 s `PROMO_LINK_VISIT` et statistiques SQL en `Decimal`.
    * Couverture mesurée sur `backend/app/modules/promotions/` : **98.3 %** (528 / 537 instructions exécutables, dont `manifest.py`, `models.py`, `permissions.py` et `router.py` à 100.0 %, `service.py` à 99.6 % et `schemas.py` à 96.3 %).

