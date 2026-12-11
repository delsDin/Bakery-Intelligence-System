# Module `orders` : Commandes Multicanales et Commande Invité

## 1. Vue d'ensemble et périmètre

* **Type de module** : Socle obligatoire (`required=True`) avec option activable `FEATURE_GUEST_CHECKOUT`.
* **Dépendances socle** : `core_auth`, `customers`, `catalog` (intégrations optionnelles conditionnées à `module_registry.is_enabled(...)` avec `deliveries`, `promotions`, `referrals`, `tracking` et `production_inventory`).
* **Objectif** : Centraliser le cycle de vie complet des commandes (web connecté, invité sans compte, atelier, WhatsApp, téléphone, SMS) avec historisation comptable des prix et coûts de fabrication, gestion des devis sur mesure, promotions, portefeuille interne, livraison, déstockage et machine à états stricte.
* **Permissions RBAC** (`permissions.py`) :
  * `orders:read` (`admin`, `commercial`, `production`, `stocks_finances`) : lister, rechercher et consulter les commandes.
  * `orders:create` (`admin`, `commercial`) : saisir une commande multicanale côté personnel et chiffrer les articles sur mesure (`/quote`).
  * `orders:status:update` (`admin`, `commercial`, `production`) : faire évoluer le statut des commandes (le rôle `production` est restreint aux seules transitions d'atelier).

## 2. Structure des fichiers du module

* `manifest.py` : déclaration du module obligatoire `orders`, du tag OpenAPI `Commandes`, des permissions et du routeur.
* `permissions.py` : définition des 3 permissions granulaires `orders:*`.
* `models.py` : énumérations `OrderChannel`, `OrderStatus` (10 statuts), `ReceptionMode` et tables `Order` / `OrderItem` avec contraintes `CHECK` de non-négativité et index composites.
* `schemas.py` : schémas Pydantic bornés (longueurs alignées DB, E.164, GPS, validation `reference_image_url`, plafonds quantités/frais/options) et séparation stricte `OrderCustomerOut` / `GuestOrderOut` / `GuestOrderReadOut` / `OrderOut`.
* `service.py` : création multicanale et invité, tarification serveur par zone, contrôle calendrier et délais, promotions, chiffrage sur mesure anti-trop-perçu, annulation autonome client, machine à états, RBAC par transition, déstockage/réintégration idempotents via `stock_movements.order_id` et effets de bord d'annulation.
* `router.py` : 11 endpoints REST sous `/api/orders` avec pagination bornée, en-tête `X-Total-Count`, recherche échappée `LIKE`, masquage conditionnel de `delivery_pin` et rate-limiting invité via `get_client_ip`.

## 3. Modèles et migrations Alembic

1. **`Order`** (`orders`) : `reference` (unique `CMD-YYYYMMDD-<8 hex>`), `customer_id`, `created_by_user_id`, `promotion_id`, `channel`, `status`, `reception_mode`, `requested_datetime`, `requested_slot`, `special_instructions`, `is_guest_order` (`server_default=false()`), `guest_access_token`, `subtotal_amount`, `discount_amount`, `delivery_fee`, `wallet_credit_used`, `total_amount`, `paid_amount`, `balance_due` (7 contraintes `>= 0`, index composites `ix_orders_status_created_at` et `ix_orders_customer_created_at`, `customer` en `lazy="select"`).
2. **`OrderItem`** (`order_items`) : `order_id`, `product_id` (nullable pour sur mesure), `product_name`, `quantity > 0`, `unit_price >= 0`, `unit_cost_snapshot >= 0`, `options_summary`, `custom_message`, `reference_image_url`, `line_total >= 0`.
3. **Traçabilité stock associée** : `stock_movements.order_id` (`FK orders.id ON DELETE SET NULL`, indexée).

Migrations Alembic associées (`backend/migrations/versions/`) :
* `a2032dece385_initial_schema_with_constraints.py`
* `4e8b2c1a9f01_behavior_tracking_guest_orders_promo_links.py`
* `f7c2a9d41e03_order_item_reference_image_url.py`
* `a7d9e3c51b24_add_order_id_to_stock_movements.py`

## 4. Endpoints REST exposés

### Commande invité (`/api/orders/guest`, `FEATURE_GUEST_CHECKOUT`)
* `POST /api/orders/guest` : création sans compte sous rate-limiting IP (`TRUSTED_PROXY_HOSTS`), réponse `GuestOrderOut` avec `guest_access_token` remis une seule fois.
* `GET /api/orders/guest/{reference}?token=...` : consultation sécurisée en temps constant (`hmac.compare_digest`), réponse `GuestOrderReadOut` sans réexposition du jeton.

### Espace client authentifié (`/api/orders/customer`)
* `POST /api/orders/customer` : création de commande web (réponse `OrderCustomerOut`, sans coûts internes ni `provider_error`).
* `GET /api/orders/customer/mine` : historique paginé (`skip >= 0`, `limit 1..200`, en-tête `X-Total-Count`).
* `GET /api/orders/customer/mine/{order_id}` : détail cloisonné par `customer.id`.
* `POST /api/orders/customer/mine/{order_id}/cancel` : annulation autonome (`nouvelle` ou `confirmee`, refusée si `paid_amount > 0`).

### Back-office personnel (`/api/orders`)
* `POST /api/orders` (`orders:create`) : saisie multicanale côté personnel.
* `GET /api/orders` (`orders:read`) : liste paginée (`X-Total-Count`) filtrable par `status`, `channel`, `customer_id`, `reception_mode`, `unpaid_only`, `q` (échappé `LIKE`), `date_from`, `date_to`.
* `GET /api/orders/{order_id}` (`orders:read`) : détail complet (`delivery.delivery_pin` masqué hors `admin`/`commercial`).
* `PATCH /api/orders/{order_id}/quote` (`orders:create`) : chiffrage des lignes sur mesure (`nouvelle`/`confirmee`) avec recalcul complet et protection anti-trop-perçu.
* `PATCH /api/orders/{order_id}/status` (`orders:status:update`) : transition contrôlée avec RBAC atelier, `auto_deduct_stock` et `restock_on_cancel`.

## 5. Règles métier et sécurité clés

* **Étanchéité des données** : `unit_cost_snapshot` et `provider_error` ne sont jamais exposés aux clients ni aux invités ; `delivery_pin` est masqué pour `production` et `stocks_finances` ; `guest_access_token` n'est pas réexposé en lecture.
* **Tarification et devis fiables** : `zone_id` obligatoire côté client/invité dès que des zones actives existent ; exclusivité des options par `option_type` ; promotions insensibles à la casse, plafonnées au sous-total éligible et refusées sur montant nul ; devis sur mesure protégé contre toute baisse sous `paid_amount + wallet_credit_used`.
* **Machine à états et effets de bord** : passage `en_livraison_ou_retrait` obligatoire avant `livree_ou_retiree` en livraison ; `balance_due == 0` obligatoire avant `terminee` ; rôle `production` cantonné aux transitions atelier ; annulation/refus restituant portefeuille et quota promo, passant la livraison en `echec` et réintégrant idempotemment le stock ; transitions de `deliveries` et de l'assistant atelier centralisées via `order_service.transition_order_status`.
* **Protection des comptes et calendrier** : blocage des clients désactivés (`400`), catégories inactives (`404`) et commandes invité sur comptes protégés par mot de passe (`409`) ; rejet des dates passées et jours/dates fermés (`ShopSettings.closed_weekdays` / `closed_dates`) ; validation `validate_safe_image_url` sur `reference_image_url`.

## 6. Tests et documentation

```bash
cd backend
.venv/bin/pytest -q tests/orders/
```

* Suites dédiées (`backend/tests/orders/`) : `test_core_order_flow.py`, `test_operational_workflows.py`, `test_backup_whatsapp_and_order_lifecycle.py`, `test_orders_security.py`, `test_orders_lifecycle_and_validation.py`, `test_orders_features_and_isolation.py`.
* Suites d'intégration associées : `tests/tracking/test_behavior_and_guest_checkout.py`, `tests/referrals/test_referrals_wallet.py`, `tests/deliveries/test_courier_tracking.py`, `tests/core_auth/test_compliance.py`.
* Inventaire exhaustif : `documentation/modules/inventaires/orders.md`.
