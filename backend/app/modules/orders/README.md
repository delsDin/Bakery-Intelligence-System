# Module `orders` : Commandes Multicanales et Commande Invité

## 1. Besoin métier et périmètre
* **Type** : Obligatoire (`required=True`) avec option activable `FEATURE_GUEST_CHECKOUT`.
* **Objectif** : Gérer le cycle complet des commandes (web connecté, invité sans compte, atelier, WhatsApp, téléphone, SMS) avec historisation comptable des prix et coûts.
* **Dépendances** : `core_auth`, `customers`, `catalog`.

## 2. Règles métier
* Machine à états stricte de 10 statuts (`nouvelle` à `terminee`, `annulee`, `refusee`).
* Contrôle du délai minimum de préparation (`min_prep_hours` produit et `min_order_hours` atelier).
* Historisation des prix unitaires, options, coûts de fabrication et remises au moment de la commande.
* Commande invité sécurisée par rate limiting et jeton `guest_access_token` vérifié en temps constant (`hmac.compare_digest`), sans accès au portefeuille interne.
* Restitution automatique du crédit portefeuille en cas d'annulation ou de refus.

## 3. Modèles, endpoints et permissions
* **Modèles** : `Order`, `OrderItem`, `OrderChannel`, `OrderStatus`, `ReceptionMode`.
* **Endpoints** : `/api/orders/*`, `/api/orders/guest`, `/api/orders/guest/{reference}`.
* **Permissions** : `orders:read`, `orders:create`, `orders:status:update`.
* **Tests associés** : `tests/test_core_order_flow.py`, `tests/test_compliance.py`, `tests/test_behavior_and_guest_checkout.py`, `tests/test_backup_whatsapp_and_order_lifecycle.py`.
