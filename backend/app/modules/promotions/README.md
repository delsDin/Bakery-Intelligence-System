# Module `promotions` : Promotions, Coupons et Liens Partageables

## 1. Vue d'ensemble et périmètre

* **Type de module** : Optionnel activable (`required=False`, protégé globalement par `require_module("promotions")`).
* **Dépendances** : `catalog`, `orders` (interaction optionnelle gardée par `module_registry.is_enabled("tracking")` pour le suivi des visites de liens promotionnels, et point d'intégration avec `referrals` et `assistants_whatsapp`).
* **Objectif** : Piloter les campagnes commerciales publiques et privées (codes coupons normalisés, liens partageables `share_token`, ciblage produit, simulation de panier avec options et suivi de performance commerciale).
* **Permissions RBAC** (`permissions.py`) :
  * `promotions:manage` (`admin`) : créer, modifier et supprimer les campagnes promotionnelles.
  * `promotions:stats` (`admin`, `commercial`, `stocks_finances`) : consulter l'inventaire back-office, le détail d'une campagne et ses statistiques de ventes et marge.

## 2. Structure des fichiers du module

* `manifest.py` : déclaration du module optionnel `promotions`, du tag OpenAPI `Promotions`, des permissions et du routeur.
* `permissions.py` : définition des 2 permissions granulaires `promotions:manage` et `promotions:stats`.
* `models.py` : énumération `DiscountType` (`percentage`, `fixed`) et tables `Promotion` / `PromotionProduct` avec contraintes `CHECK`, index unique fonctionnel insensible à la casse `uq_promotions_code_lower`, contrainte unique `uq_promotion_products_pair` et propriété `eligible_product_ids`.
* `schemas.py` : schémas Pydantic bornés pour PostgreSQL, normalisation UTC des dates, normalisation majuscules des codes, rejet explicite des `null` sur les champs obligatoires en `PATCH`, support `option_ids` sur la validation panier, vue publique `PromotionPublicOut` sans compteurs internes, et statistiques typées en `Decimal`.
* `service.py` : couche métier dédiée (listes publique et back-office, CRUD sous verrou SQL `FOR UPDATE`, protection des paramètres financiers après usage, obligation d'au moins un identifiant `code` ou `share_token`, nettoyage post-commit des bannières WebP orphelines dans `promotions/`, agrégation SQL directe des statistiques, résolution insensible à la casse, déduplication des visites `PROMO_LINK_VISIT` et calcul panier aligné sur `orders/service.py`).
* `router.py` : 9 endpoints REST sous `/api/promotions` avec pagination bornée, en-tête `X-Total-Count`, paramètre de chemin `token_or_code` borné (`1..64`), filtre textuel échappé `q` et rate-limiting public IP via `get_client_ip`.

## 3. Modèles et migrations Alembic

1. **`Promotion`** (`promotions`) : `name` (`String(150)`), `code` (`String(50)`, unique, indexée + index fonctionnel partiel `uq_promotions_code_lower` sur `lower(code)`), `share_token` (`String(64)`, unique, indexée), `description`, `image_url` (`String(500)`), `discount_type`, `discount_value > 0`, `min_order_amount >= 0`, `start_date`, `end_date > start_date`, `max_uses`, `current_uses >= 0`, `is_active`, `is_public` (`Boolean`, `server_default=true()`, indexée).
2. **`PromotionProduct`** (`promotion_products`) : `promotion_id` (`FK promotions.id ON DELETE CASCADE`), `product_id` (`FK products.id ON DELETE CASCADE`), contrainte unique `uq_promotion_products_pair` sur `(promotion_id, product_id)`.

Migrations Alembic associées (`backend/migrations/versions/`) :
* `a2032dece385_initial_schema_with_constraints.py`
* `4e8b2c1a9f01_behavior_tracking_guest_orders_promo_links.py`
* `c2e4f8a19b37_promotion_is_public_visibility.py`
* `d4f6a9b28e13_promotion_code_case_insensitive_and_product_unique.py`

## 4. Endpoints REST exposés

### Vitrine publique et validation panier
* `GET /api/promotions` : liste paginée (`X-Total-Count`) des seules offres publiques (`is_public=True`), actives, dans leur fenêtre de validité et non épuisées (`PromotionPublicOut`, sans `current_uses` ni `max_uses`).
* `GET /api/promotions/link/{token_or_code}` : résolution publique d'un lien ou d'un code (`1..64` caractères, insensible à la casse) sous rate-limiting IP (`promotion_public_rate_limiter`), avec écriture dédupliquée (60 s) d'un `UserBehaviorEvent` uniquement si `tracking` est actif.
* `POST /api/promotions/validate` : simulation publique d'une promotion sur un panier (avec `option_ids`) sous rate-limiting IP, strictement alignée sur les règles de calcul de `orders/service.py`.

### Back-office personnel
* `GET /api/promotions/admin` (`promotions:stats`) : inventaire complet paginé (`X-Total-Count`) filtrable par `active_only`, `is_public` et recherche échappée `q` (nom, code, description).
* `GET /api/promotions/{promotion_id}` (`promotions:stats`) : détail complet d'une campagne (`PromotionOut`).
* `POST /api/promotions` (`promotions:manage`) : création avec normalisation du code, validation d'existence des `product_ids` et journalisation `AuditLog`.
* `PATCH /api/promotions/{promotion_id}` (`promotions:manage`) : mise à jour partielle sous verrou SQL `FOR UPDATE`, verrouillage de `code`, `share_token`, `discount_type` et `discount_value` dès la première utilisation, maintien obligatoire d'au moins un identifiant (`code` ou `share_token`), contrôle `max_uses >= current_uses` et nettoyage post-commit de l'ancienne bannière orpheline.
* `DELETE /api/promotions/{promotion_id}` (`promotions:manage`) : suppression définitive sous verrou SQL `FOR UPDATE` uniquement si inutilisée (`409` sinon), détachement des événements `tracking`, `AuditLog` et nettoyage de la bannière orpheline.
* `GET /api/promotions/{promotion_id}/stats` (`promotions:stats`) : statistiques calculées par agrégation SQL directe (`orders_count`, `total_sales`, `total_discount_given`, `estimated_gross_margin` en `Decimal`, excluant commandes annulées et refusées).

## 5. Règles métier et sécurité clés

* **Confidentialité et isolation modulaire** : les coupons individuels (notamment les récompenses de parrainage `PARRAIN-*`) portent `is_public=False` et sont exclus de `GET /api/promotions` ainsi que des réponses des assistants clients et WhatsApp, tout en restant utilisables par le bénéficiaire qui connaît son code ; lorsque `promotions` est désactivé (`DISABLED_MODULES`), les routes renvoient `404` et les assistants n'annoncent aucune promotion.
* **Protection anti-abus** : `GET /api/promotions/link/{token_or_code}` et `POST /api/promotions/validate` appliquent `promotion_public_rate_limiter` (30 requêtes / 60 s par IP) via `get_client_ip` (`TRUSTED_PROXY_HOSTS`).
* **Parité exacte avec la commande** : `POST /api/promotions/validate` charge produits et options par lot, vérifie `product.is_active`, `product.is_available` et `product.category.is_active`, applique les suppléments d'options `option_ids` avec exclusivité par `option_type`, rejette les paniers à montant éligible nul et plafonne toute remise en pourcentage au sous-total éligible.
* **Intégrité financière et média** : modification des champs financiers et suppression bloquées en `409` dès qu'une promotion a été utilisée ou associée à une commande ; nettoyage média restreint au dossier `promotions/` avec vérification d'absence de référence restante après commit.

## 6. Tests et documentation

```bash
cd backend
.venv/bin/pytest -q tests/promotions/
```

* Suites dédiées (`backend/tests/promotions/`) : `test_promotions_security.py`, `test_promotions_integrity_and_validation.py`, `test_promotions_management_and_stats.py` (couverture mesurée du module : **98.3 %**, 535 / 544 instructions).
* Suites d'intégration associées : `tests/tracking/test_behavior_and_guest_checkout.py`, `tests/core_auth/test_compliance.py`, `tests/referrals/test_referrals_wallet.py`, `tests/orders/test_core_order_flow.py`.
* Inventaire exhaustif : `documentation/modules/inventaires/promotions.md`.
