# Module `orders` : Commandes Multicanales et Commande Invité

## 1. Besoin métier et périmètre
* **Type** : Socle obligatoire (`required=True`) avec option activable `FEATURE_GUEST_CHECKOUT`.
* **Objectif** : Centraliser le cycle de vie complet des commandes (web connecté, invité sans compte, atelier, WhatsApp, téléphone, SMS) avec historisation comptable des prix, coûts de fabrication, remises, crédit portefeuille et livraison.
* **Dépendances socle** : `core_auth`, `customers`, `catalog`.
* **Intégrations optionnelles conditionnées à `module_registry.is_enabled(...)`** : `deliveries`, `promotions`, `referrals`, `tracking`, `production_inventory`.

## 2. Règles métier et sécurité
* **Séparation des vues de sortie** :
  * Les routes client et invité (`OrderCustomerOut`, `GuestOrderOut`, `GuestOrderReadOut`) n'exposent jamais `unit_cost_snapshot` ni `provider_error`.
  * Le jeton `guest_access_token` n'est renvoyé qu'une seule fois à la création (`POST /api/orders/guest`) et jamais réexposé en consultation (`GET /api/orders/guest/{reference}`).
  * Côté personnel (`OrderOut`), `delivery.delivery_pin` est masqué hors rôles autorisés (`admin`, `commercial`).
* **Tarification et promotions** :
  * Historisation des prix unitaires, options (exclusivité par `option_type`), coûts de fabrication et totaux au moment de la commande.
  * Lorsque des zones tarifaires actives (`DeliveryZone`) existent, les commandes client et invité en mode livraison doivent sélectionner un `zone_id` valide dont le tarif serveur fait foi.
  * Recherche des codes promotionnels insensible à la casse, plafonnement des remises en pourcentage au sous-total éligible, refus sur sous-total éligible nul, et restitution automatique du quota en cas d'annulation ou de refus.
  * Chiffrage des articles sur mesure (`product_id=None`) via `PATCH /api/orders/{order_id}/quote` tant que la commande est `nouvelle` ou `confirmee`.
* **Calendrier et délais** :
  * Rejet des dates souhaitées (`requested_datetime`) dans le passé et des jours ou dates de fermeture configurés dans `ShopSettings` (`closed_weekdays`, `closed_dates`).
  * Contrôle du délai minimum de préparation (`min_prep_hours` produit et `min_order_hours` atelier).
* **Machine à états et RBAC** :
  * Cycle strict de 10 statuts (`nouvelle` à `terminee`, `annulee`, `refusee`).
  * Le rôle `production` est limité aux transitions d'atelier (`en_attente_production`, `en_preparation`, `prete`).
  * En mode livraison, le passage par `en_livraison_ou_retrait` est obligatoire avant `livree_ou_retiree`.
  * La clôture (`terminee`) exige un solde restant dû nul (`balance_due == 0`).
  * L'annulation ou le refus restitue le crédit portefeuille, le quota promotionnel, bascule la livraison associée au statut `echec`, met à jour les paiements et peut réintégrer idempotemment le stock via `stock_movements.order_id`.
* **Commande invité et protection des comptes** :
  * Limitation de débit basée sur `get_client_ip` (`TRUSTED_PROXY_HOSTS`) et vérification du jeton en temps constant (`hmac.compare_digest`), sans accès au portefeuille interne.
  * Blocage des commandes sur comptes clients désactivés (`is_active=False`) ou produits de catégories inactives, et refus (`409`) des commandes invité sur un numéro déjà rattaché à un compte protégé par mot de passe.

## 3. Modèles, endpoints et permissions
* **Modèles** : `Order`, `OrderItem`, `OrderChannel`, `OrderStatus`, `ReceptionMode`.
* **Permissions** : `orders:read` (`admin`, `commercial`, `production`, `stocks_finances`), `orders:create` (`admin`, `commercial`), `orders:status:update` (`admin`, `commercial`, `production`).
* **Endpoints** :
  * `POST /api/orders/guest` : création d'une commande invité (`FEATURE_GUEST_CHECKOUT`).
  * `GET /api/orders/guest/{reference}?token=...` : consultation sécurisée d'une commande invité.
  * `POST /api/orders/customer` : création d'une commande web client authentifié.
  * `GET /api/orders/customer/mine` : liste paginée des commandes du client (`X-Total-Count`).
  * `GET /api/orders/customer/mine/{order_id}` : détail d'une commande du client.
  * `POST /api/orders/customer/mine/{order_id}/cancel` : annulation autonome client (`nouvelle` ou `confirmee`).
  * `POST /api/orders` : saisie multicanale côté personnel (`orders:create`).
  * `GET /api/orders` : liste paginée (`X-Total-Count`) avec filtres `status`, `channel`, `customer_id`, `reception_mode`, `unpaid_only`, `q`, `date_from`, `date_to` (`orders:read`).
  * `GET /api/orders/{order_id}` : détail commande côté personnel (`orders:read`).
  * `PATCH /api/orders/{order_id}/quote` : chiffrage des lignes sur mesure (`orders:create`).
  * `PATCH /api/orders/{order_id}/status` : transition de statut contrôlée (`orders:status:update`).
* **Tests associés** :
  * `tests/orders/test_core_order_flow.py`
  * `tests/orders/test_operational_workflows.py`
  * `tests/orders/test_backup_whatsapp_and_order_lifecycle.py`
  * `tests/orders/test_orders_security.py`
  * `tests/orders/test_orders_lifecycle_and_validation.py`
  * `tests/orders/test_orders_features_and_isolation.py`
  * `tests/tracking/test_behavior_and_guest_checkout.py`
  * `tests/referrals/test_referrals_wallet.py`
  * `tests/core_auth/test_compliance.py`
