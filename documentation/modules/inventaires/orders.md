# Inventaire complet des fonctionnalités du module Commandes (`orders`)

Ce document recense de manière exhaustive **l'ensemble des fonctionnalités intégrées** dans le module `backend/app/modules/orders/` ainsi que ses points d'intégration directs (`core_auth`, `customers`, `catalog`, `deliveries`, `payments`, `promotions`, `referrals`, `production_inventory`, `tracking`, `assistants_whatsapp`).

## 1. Architecture modulaire, manifeste et permissions RBAC

1. **Manifeste déclaratif obligatoire** (`backend/app/modules/orders/manifest.py`) : module nommé `orders`, marqué `required=True`, dépendant du socle `core_auth`, `customers` et `catalog`, exposant le tag OpenAPI `Commandes`, 1 routeur (`orders_router`) et 3 permissions granulaires.
2. **Matrice de 3 permissions RBAC granulaires** (`backend/app/modules/orders/permissions.py`) :
   * `orders:read` (`admin`, `commercial`, `production`, `stocks_finances`) : lister, filtrer et consulter les commandes en back-office.
   * `orders:create` (`admin`, `commercial`) : enregistrer une commande multicanale côté personnel et chiffrer les lignes sur mesure (`/quote`).
   * `orders:status:update` (`admin`, `commercial`, `production`) : faire évoluer le statut d'une commande dans la machine à états (avec restriction métier du rôle `production` aux seules transitions d'atelier).
3. **Activation conditionnelle de la commande invité** : routes `POST /api/orders/guest` et `GET /api/orders/guest/{reference}` protégées par la dépendance `require_guest_checkout` (`FEATURE_GUEST_CHECKOUT`).
4. **Isolation vis-à-vis des modules optionnels** (`service.py`) : chaque intégration optionnelle vérifie `module_registry.is_enabled(...)` avant exécution :
   * `deliveries` : refus `400` sur `reception_mode="livraison"` si désactivé.
   * `promotions` : refus `400` sur `promotion_code` ou `promotion_link_token` si désactivé.
   * `referrals` : refus `400` sur `use_wallet_credit=True` si désactivé ; récompense parrainage sur `terminee` ignorée si désactivé (la restitution d'un crédit portefeuille déjà débité reste assurée à l'annulation).
   * `tracking` : écriture et rattachement de `UserBehaviorEvent` ignorés si désactivé.
   * `production_inventory` : refus `400` sur `auto_deduct_stock=True` et saut de `restock_on_cancel` si désactivé.

## 2. Modèle de données SQLAlchemy, contraintes DB et migrations Alembic

5. **Énumérations métier** (`models.py`) :
   * `OrderChannel` : `web`, `atelier`, `whatsapp`, `phone`, `sms`.
   * `OrderStatus` (10 statuts) : `nouvelle`, `confirmee`, `en_attente_production`, `en_preparation`, `prete`, `en_livraison_ou_retrait`, `livree_ou_retiree`, `terminee`, `annulee`, `refusee`.
   * `ReceptionMode` : `retrait`, `livraison`.
6. **Table `orders` (`Order`)** (`models.py`) :
   * Identifiants et relations : `id`, `reference` (`String(40)`, unique, indexée), `customer_id` (`FK customers.id ON DELETE RESTRICT`, indexée), `created_by_user_id` (`FK users.id ON DELETE SET NULL`, indexée), `promotion_id` (`FK promotions.id ON DELETE SET NULL`, indexée).
   * Métadonnées métier et invité : `channel`, `status`, `reception_mode`, `requested_datetime` (`DateTime(timezone=True)`), `requested_slot` (`String(80)`), `special_instructions` (`Text`), `is_guest_order` (`Boolean`, `server_default=false()`), `guest_access_token` (`String(64)`, unique, indexée).
   * Historisation comptable (`Numeric(12, 2)`) : `subtotal_amount`, `discount_amount`, `delivery_fee`, `wallet_credit_used`, `total_amount`, `paid_amount`, `balance_due`, protégés par 7 `CheckConstraint` de non-négativité.
   * Index composites : `ix_orders_status_created_at` (`status`, `created_at`) et `ix_orders_customer_created_at` (`customer_id`, `created_at`), horodatage `TimestampMixin`.
   * Relations optimisées : `customer` en `lazy="select"` (supprime la requête `IN (...)` superflue sur les listes), `items`, `payments` et `delivery` en `lazy="selectin"` avec `cascade="all, delete-orphan"`.
7. **Table `order_items` (`OrderItem`)** (`models.py`) :
   * Champs : `id`, `order_id` (`FK orders.id ON DELETE CASCADE`, indexée), `product_id` (`FK products.id ON DELETE SET NULL`, indexée, nullable pour les articles sur mesure), `product_name` (`String(160)`), `quantity` (`Integer`), `unit_price`, `unit_cost_snapshot`, `options_summary` (`Text`), `custom_message` (`String(255)`), `reference_image_url` (`String(500)`), `line_total`.
   * 4 `CheckConstraint` : `quantity > 0`, `unit_price >= 0`, `unit_cost_snapshot >= 0`, `line_total >= 0`.
8. **Traçabilité stock sur `stock_movements`** (`production_inventory/inventory_models.py`) : colonne `order_id` (`FK orders.id ON DELETE SET NULL`, contrainte nommée `fk_stock_movements_order_id`, indexée) reliant directement déstockages de production et réintégrations d'annulation.
9. **Migrations Alembic associées** (`backend/migrations/versions/`) :
   * `a2032dece385_initial_schema_with_constraints.py` : création initiale des tables `orders` et `order_items` avec contraintes de montants positifs.
   * `4e8b2c1a9f01_behavior_tracking_guest_orders_promo_links.py` : ajout de `is_guest_order` et `guest_access_token` sur `orders`.
   * `f7c2a9d41e03_order_item_reference_image_url.py` : ajout de `reference_image_url` sur `order_items`.
   * `a7d9e3c51b24_add_order_id_to_stock_movements.py` : ajout de `order_id` et de son index sur `stock_movements` (compatible SQLite et PostgreSQL via `batch_alter_table`).

## 3. Validation Pydantic, bornes PostgreSQL et étanchéité des réponses

10. **Validation stricte des entrées** (`schemas.py`) :
    * `OrderItemCreate` : `quantity` borné (`1..500`), `option_ids` borné (`max_length=20`, `default_factory=list`), `custom_product_name <= 160`, `custom_specifications <= 1000`, `custom_message <= 255`, nettoyage des espaces superflus et validation de `reference_image_url` par `validate_safe_image_url` (chemins `/media/...`, `/api/media/private/...` sans traversée `..` ni `\`, et URLs HTTPS sûres ; rejet `422` de `javascript:`, `data:`, `file:`).
    * `DeliveryInput` : `recipient_name` (`2..150`, non blanc après `.strip()`), `recipient_phone` normalisé et validé E.164 (`validate_e164_phone`), `address` (`3..255`, non blanc après `.strip()`), `zone <= 100`, `destination_latitude` (`-90..90`), `destination_longitude` (`-180..180`), `instructions <= 1000`, `fee` (`0..1 000 000`).
    * `OrderCreate` et `GuestOrderCreate` : `items` borné (`1..50`), `requested_slot <= 80`, `special_instructions <= 2000`, `promotion_code <= 60`, `promotion_link_token <= 100`, `session_id <= 100` ; sur `GuestOrderCreate`, `guest_first_name` et `guest_last_name` doivent comporter au moins 2 caractères utiles après `.strip()` et `guest_phone` est validé E.164.
    * `CustomItemQuoteInput` / `OrderQuoteUpdate` : `order_item_id > 0`, `unit_price` et `unit_cost_snapshot` bornés (`0..10 000 000`), `options_summary <= 1000`, `items` (`1..50`).
11. **Séparation stricte des schémas de sortie** (`schemas.py`, `payments/schemas.py`, `router.py`) :
    * `OrderItemPublicOut` : exclut systématiquement `unit_cost_snapshot` (coût de fabrication interne).
    * `PaymentPublicOut` : exclut systématiquement `provider_error` (diagnostics bruts des passerelles de paiement).
    * `OrderCustomerOut` : utilisé sur `POST /api/orders/customer`, `GET /api/orders/customer/mine`, `GET /api/orders/customer/mine/{order_id}` et `POST /api/orders/customer/mine/{order_id}/cancel` (expose `delivery.delivery_pin` au client propriétaire, sans coût interne ni erreur fournisseur).
    * `GuestOrderOut` : utilisé uniquement à la création `POST /api/orders/guest` (inclut `guest_access_token` remis une seule fois).
    * `GuestOrderReadOut` : utilisé sur `GET /api/orders/guest/{reference}` (sans réexposition de `guest_access_token`, ni `unit_cost_snapshot`, ni `provider_error`).
    * `OrderOut` (back-office) : inclut `unit_cost_snapshot` et `PaymentOut`, mais `_serialize_staff_order()` masque `delivery.delivery_pin` à `None` en réponse (sans modifier la base) pour tout rôle ne disposant ni de `admin` ni de `commercial` (notamment `production` et `stocks_finances`).

## 4. Création multicanale, tarification, calendrier, promotions et livraison

12. **Contrôles d'éligibilité client et catalogue** (`service.py`) :
    * Vérifie l'existence (`404`) et l'état actif (`customer.is_active`, sinon `400`) du client.
    * Vérifie pour chaque produit catalogue `product.is_active`, `product.is_available` et `product.category.is_active` (sinon `404`).
    * Supporte les lignes sur mesure (`product_id=None`, nom obligatoire `custom_product_name`, prix initial `0.00` en attente de devis, photo modèle optionnelle `reference_image_url`).
13. **Options de personnalisation et calcul des coûts** (`service.py`) :
    * Vérifie l'appartenance au produit et `is_active=True` pour chaque `option_id` (`400` sinon).
    * Empêche la sélection simultanée de plusieurs options partageant le même `option_type` sur un même article (`400`).
    * Calcule et fige le coût unitaire de fabrication (`compute_product_production_cost` : coût ingrédients de la recette ramené au rendement + `packaging_cost`).
14. **Calendrier atelier et délai minimum de préparation** (`service.py`) :
    * Normalise les dates naïves en UTC (`_ensure_aware`), interdit les dates dans le passé (`now - 5 min` -> `400`) quel que soit le canal.
    * Vérifie `ShopSettings.closed_weekdays` (0..6) et `ShopSettings.closed_dates` (dates ISO, parsing défensif tolérant les valeurs malformées) et refuse (`400`) toute commande sur un jour fermé.
    * Applique le délai minimum `max(max_product_prep_hours, shop_cfg.min_order_hours)` (automatique sur web/invité, paramétrable via `whatsapp_enforce_min_delay` pour les canaux `whatsapp` et `atelier`).
15. **Promotions et liens promotionnels** (`service.py`) :
    * Résolution par `promotion_code` (insensible à la casse) ou `promotion_link_token` (`share_token` ou code insensible à la casse) sous verrou `.with_for_update()`.
    * Vérification `is_active`, fenêtre `start_date..end_date`, `max_uses`, `min_order_amount`, ciblage éventuel `promo.products` et rejet `400` sur sous-total éligible nul (empêche la consommation de quota sur commande 100 % sur mesure à `0.00`).
    * Plafonnement strict de la remise (`percentage` et `fixed`) à `eligible_subtotal`, garantissant `total_amount >= 0`, puis incrément atomique de `promo.current_uses`.
16. **Tarification serveur des frais de livraison** (`service.py`) :
    * Si `zone_id` est fourni : résolution de la `DeliveryZone` active (`404` sinon) et imposition du tarif serveur `zone_obj.fee` (le `fee` envoyé par le client est ignoré).
    * Si `zone_id` est omis sur une route publique (`require_delivery_zone_if_configured=True` sur `/customer` et `/guest`) et qu'au moins une `DeliveryZone` active existe en base : rejet `400` obligatoire (empêche tout contournement à `fee=0.00`). Le personnel (`POST /api/orders`) conserve la possibilité de saisir un tarif hors-zone personnalisé.
    * Création de la `Delivery` associée avec troncature sûre de `zone` à 100 caractères et génération d'un code PIN de réception (`tracking_service.generate_delivery_pin()`).
17. **Génération résiliente de référence, portefeuille, tracking et notifications** (`service.py`) :
    * Référence horodatée `CMD-YYYYMMDD-<8 hex>` avec boucle de 5 tentatives protégées par `savepoint` (`db.begin_nested()`) en cas de collision `IntegrityError` (`409` après épuisement).
    * Débit atomique optionnel du crédit portefeuille interne (`referral_service.debit_wallet_for_order`) sur commande authentifiée uniquement (strictement interdit en mode invité).
    * Rattachement conditionnel (`link_anonymous_session`) des événements anonymes `UserBehaviorEvent(session_id)` et journalisation de `BehaviorEventType.ORDER_COMPLETED` avec `json.dumps`.
    * Écriture `AuditLog` (`create_order` / `create_guest_order`) et déclenchement post-commit asynchrone de `notification_service.notify_order_created`.

## 5. Commande invité sécurisée (`router.py`, `service.py`)

18. **Création de commande invité** (`POST /api/orders/guest`) :
    * Protégée par `require_guest_checkout` et `guest_order_rate_limiter` (20 requêtes / 300 s par IP) utilisant `get_client_ip(request)` (`app/core/rate_limit.py`, qui n'honore `X-Forwarded-For` de droite à gauche que derrière `settings.TRUSTED_PROXY_HOSTS`).
    * Recherche du client par téléphone normalisé E.164 : rejet `400` si fiche désactivée, rejet `409 Conflict` si un compte protégé par mot de passe (`password_hash IS NOT NULL`) existe déjà pour ce numéro.
    * Création d'une fiche CRM sans mot de passe protégée par `savepoint` (`IntegrityError` concurrent rattrapé avec relecture et recontrôle `is_active` / `password_hash`). Ignore un `guest_email` déjà utilisé par un autre client sans déclencher d'erreur `500`.
    * Interdit la réattribution rétroactive des événements `UserBehaviorEvent` anonymes lorsqu'une commande invité cible une fiche CRM préexistante (`link_anonymous_session=is_new_guest_customer`).
19. **Consultation sécurisée d'une commande invité** (`GET /api/orders/guest/{reference}?token=...`) :
    * Protégée par `require_guest_checkout` et `guest_order_rate_limiter` sur les échecs (`guest_lookup:<ip>`).
    * Vérification en temps constant (`hmac.compare_digest`) du `guest_access_token` (`404` si référence absente, commande non invité ou jeton invalide), réponse `GuestOrderReadOut` sans réexposition du jeton.

## 6. Chiffrage sur mesure et annulation autonome client

20. **Chiffrage / devis des commandes sur mesure** (`PATCH /api/orders/{order_id}/quote`, `orders:create`) :
    * Verrou `.with_for_update()` sur la commande, limité aux statuts `nouvelle` et `confirmee` (`400` au-delà).
    * Vérifie l'absence de doublon d'`order_item_id`, l'appartenance à la commande (`404`) et que chaque ligne est bien sur mesure (`product_id IS NULL`, sinon `400`).
    * Calcule en projection avant toute mutation ORM : nouveau sous-total, recalcul de la remise globale (remise à `0.00` si le sous-total repasse sous `promo.min_order_amount`, conservation des remises ciblées catalogue), nouveau total et contrôle `new_total >= paid_amount + wallet_credit_used` (`400` sinon, bloquant tout trop-perçu silencieux).
    * Met à jour `unit_price`, `line_total`, `unit_cost_snapshot`, `options_summary`, `subtotal_amount`, `discount_amount`, `total_amount`, `balance_due` et journalise `quote_custom_order` dans `AuditLog`.
21. **Annulation autonome client** (`POST /api/orders/customer/mine/{order_id}/cancel`, client authentifié) :
    * Verrouille la commande par `(Order.id == order_id, Order.customer_id == customer.id)` avec `.with_for_update()` (`404` hors propriété).
    * Autorisée uniquement aux statuts `nouvelle` et `confirmee` (`400` sinon) et refusée (`400`) si la commande a déjà fait l'objet d'un paiement (`paid_amount > 0`), afin que le remboursement soit traité par l'atelier.
    * Délègue la transition et tous les effets de bord à `transition_order_status(..., OrderStatus.CANCELLED)`.

## 7. Machine à états, RBAC par transition, stock et effets de bord

22. **Transition de statut contrôlée** (`PATCH /api/orders/{order_id}/status`, `orders:status:update`) :
    * Verrou `.with_for_update()`, `404` si absente, idempotente si `new_status == order.status`.
    * **RBAC fin par transition** : un utilisateur ne possédant ni `admin` ni `commercial` (cas du rôle `production`) est limité aux transitions d'atelier (`en_attente_production`, `en_preparation`, `prete`), tout autre statut cible retourne `403`.
    * **Validation des transitions autorisées** (`ALLOWED_STATUS_TRANSITIONS`, sinon `400`).
    * **Protection du flux livraison** : interdit le saut direct `prete -> livree_ou_retiree` pour `ReceptionMode.DELIVERY` (`400`, sauf confirmation via le portail livreur / WhatsApp avec `allow_delivery_direct_complete=True`).
    * **Intégrité financière à la clôture** : interdit le passage à `terminee` tant que `balance_due > 0` (`400`).
    * Journalisation `AuditLog` (`update_order_status`) et notification client post-commit `notification_service.notify_order_status_changed`.
    * Paramètre `commit: bool = True` permettant aux modules `deliveries` (`start_delivery`, `confirm_delivery`) et `assistants_whatsapp` (`staff_commands_service.py`) de centraliser les transitions de `order.status` au sein d'une transaction atomique unique.
23. **Déstockage automatique idempotent en production** (`_deduct_order_recipe_ingredients`) :
    * Déclenché sur `auto_deduct_stock=True` lors du passage à `en_preparation` (gardé par `module_registry.is_enabled("production_inventory")`).
    * Idempotent : vérifie qu'aucun `StockMovement(OUT)` n'existe déjà pour `order_id` ou la raison de production de la commande.
    * Charge tous les produits concernés en une requête groupée (`Product.id.in_(...)`), agrège les besoins par ingrédient, verrouille chaque `Ingredient` avec `.with_for_update()`, refuse (`400`) si le stock disponible est insuffisant, déduit et trace `StockMovement(OUT, order_id=order.id)`.
24. **Effets de bord cohérents sur annulation ou refus** (`_handle_order_cancellation_side_effects`) :
    * Restitution du crédit portefeuille (`referral_service.refund_wallet_for_cancelled_order`).
    * Restitution du quota promotionnel (`promo.current_uses -= 1` sous `.with_for_update()`).
    * Bascule des paiements `CONFIRMED -> REFUNDED` (journalisé `refund_payments_on_order_cancel` dans `AuditLog`) et `PENDING -> CANCELLED`, remise à `0.00` de `paid_amount` et `balance_due`.
    * Clôture en `DeliveryStatus.FAILED` de la livraison associée (si elle n'est pas déjà `DELIVERED`) afin d'éviter toute tournée orpheline.
    * Réintégration optionnelle et idempotente des matières premières (`restock_on_cancel=True` depuis `en_preparation`, via `stock_movements.order_id` avec compatibilité sur `reason`, générant des `StockMovement(ADJUSTMENT, order_id=order.id)`).
25. **Déclenchement parrainage à la clôture** : lors du passage à `terminee`, déclenche `referral_service.process_referral_reward_on_order_completed` si le module `referrals` est actif.

## 8. Consultation, recherche et pagination (`router.py`)

26. **Espace client authentifié** :
    * `GET /api/orders/customer/mine` : liste paginée (`skip >= 0`, `limit 1..200`) triée par `id DESC`, avec en-tête `X-Total-Count`.
    * `GET /api/orders/customer/mine/{order_id}` : détail cloisonné par `customer.id` (`404` hors propriété).
27. **Back-office personnel** (`orders:read`) :
    * `GET /api/orders` : filtres combinables `status`, `channel`, `customer_id`, `reception_mode`, `unpaid_only`, `q` (recherche insensible à la casse sur `reference`, `first_name`, `last_name`, `phone` avec échappement des jokers `LIKE` `\`, `%`, `_`), `date_from`, `date_to`, pagination bornée (`skip >= 0`, `limit 1..200`) et en-tête `X-Total-Count`.
    * `GET /api/orders/{order_id}` : détail complet avec masquage conditionnel de `delivery.delivery_pin`.

## 9. Couverture de tests automatisés

28. **6 suites dédiées dans `backend/tests/orders/`** (et couverture transversale dans `tracking`, `referrals`, `deliveries`, `payments`, `core_auth`, `core`, `assistants_whatsapp`) :
    * `test_core_order_flow.py` : parcours complet catalogue, recettes, promotions, commande client, paiement partiel, commande WhatsApp staff et tableau de bord.
    * `test_operational_workflows.py` : tarification par zone, affectation livreur, déstockage automatique, finalisation, fidélité et restrictions RBAC.
    * `test_backup_whatsapp_and_order_lifecycle.py` : déstockage, annulation avec réintégration stock et cycle de vie commande/livraison.
    * `test_orders_security.py` : étanchéité des schémas publics/staff (`unit_cost_snapshot`, `provider_error`, `guest_access_token`, `delivery_pin`), verrouillage serveur des frais par zone, validation `reference_image_url`, rate-limit `TRUSTED_PROXY_HOSTS`, protection des comptes enregistrés et sessions tracking, blocage clients et catégories inactifs.
    * `test_orders_lifecycle_and_validation.py` : interdiction du saut `prete -> livree_ou_retiree` en livraison, refus clôture impayée, restriction RBAC du rôle `production`, échec automatique de la livraison sur annulation, plafonnement et casse promo, reprise collision référence et bornes PostgreSQL/Pydantic.
    * `test_orders_features_and_isolation.py` : annulation autonome client (et refus si déjà payée), chiffrage sur mesure (et garde-fou anti-trop-perçu), `X-Total-Count` et filtres combinés + échappement `LIKE`, calendrier de fermeture et options exclusives, traçabilité `stock_movements.order_id`, garde-fous `module_registry.is_enabled`, branches d'erreur et plafonds schémas.

