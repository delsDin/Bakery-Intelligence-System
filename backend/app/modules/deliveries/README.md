# Module `deliveries` : Livraisons, Portail Livreur et Suivi GPS

## 1. Besoin métier et périmètre
* **Type** : Optionnel activable (`required=False`).
* **Objectif** : Organiser les zones tarifaires, assigner des livreurs, fournir un portail livreur mobile et diffuser le suivi GPS temps réel aux clients (connectés ou invités).
* **Dépendances** : `orders`.

## 2. Règles métier
* Code PIN à 6 chiffres généré à la commande, masqué au livreur (`CourierDeliveryOut`), vérifié en temps constant (`hmac.compare_digest`) avec limitation anti force brute (`429`).
* Flux WebSocket authentifié par premier message JSON (`{"type": "auth", "token": "..."}`) et suivi REST accessible aussi aux commandes invité via `guest_token`.
* Preuve photo de livraison validée contre les schémas dangereux.

## 3. Modèles, endpoints et permissions
* **Modèles** : `DeliveryZone`, `Courier`, `Delivery`, `DeliveryStatus`.
* **Endpoints** : `/api/deliveries/*`, `WS /api/ws/deliveries/{order_id}`.
* **Permissions** : `deliveries:zones:manage`, `deliveries:couriers:manage`, `deliveries:dispatch`, `deliveries:courier:portal`.
* **Tests associés** : `tests/test_courier_tracking.py`, `tests/test_security_controls.py`, `tests/test_behavior_and_guest_checkout.py`.
