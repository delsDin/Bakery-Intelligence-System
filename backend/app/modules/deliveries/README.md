# Module `deliveries` : Livraisons, Portail Livreur et Suivi GPS

## 1. Vue d'ensemble et périmètre

* **Type de module** : Optionnel activable (`required=False`, protégé globalement par `require_module("deliveries")`).
* **Dépendances** : `orders` (intégrations coordonnées avec `customers`, `catalog/media_router`, `analytics_ml` et `assistants_whatsapp`, gardées par `module_registry.is_enabled("deliveries")`).
* **Objectif** : Gérer les zones tarifaires, les profils livreurs reliables à un compte staff, le dispatch back-office avec machine à états stricte, le portail livreur mobile sécurisé par code PIN et la diffusion temps réel des positions GPS via REST et WebSocket.
* **Permissions RBAC** (`permissions.py`) :
  * `deliveries:zones:manage` (`admin`) : créer, modifier et supprimer les zones tarifaires.
  * `deliveries:couriers:manage` (`admin`, `commercial`) : gérer et supprimer les profils livreurs inutilisés.
  * `deliveries:list` (`admin`, `commercial`, `production`) : consulter les livraisons et l'inventaire back-office des zones (avec masquage de `delivery_pin` hors `admin` et `commercial`).
  * `deliveries:dispatch` (`admin`, `commercial`) : affecter/désassigner des livreurs et faire évoluer une livraison selon la machine à états.
  * `deliveries:courier:portal` (`admin`, `livreur`) : consulter sa tournée, démarrer, remonter le GPS, confirmer par PIN ou déclarer un échec.

## 2. Structure des fichiers du module

* `manifest.py` : déclaration du module optionnel `deliveries`, du tag OpenAPI `Livraisons et Suivi GPS`, des 5 permissions et du routeur.
* `permissions.py` : définition des 5 permissions granulaires `deliveries:*`.
* `models.py` : énumération `DeliveryStatus` (`en_attente`, `assignee`, `en_cours`, `livree`, `echec`) et tables `DeliveryZone`, `Courier`, `Delivery` avec contraintes `CHECK` et index unique fonctionnel insensible à la casse `uq_delivery_zones_name_lower`.
* `schemas.py` : 13 schémas Pydantic centralisés avec bornes PostgreSQL, validation E.164 (`validate_e164_phone`), validation `math.isfinite` sur GPS, rejet des `null` explicites en `PATCH`, exposition de `destination_latitude`/`destination_longitude` et `zone`, et vue `CourierDeliveryOut` sans PIN.
* `service.py` : toute la logique métier (CRUD sous verrou `FOR UPDATE`, `ALLOWED_DELIVERY_TRANSITIONS`, synchronisation avec `order_service.transition_order_status`, vérification PIN en temps constant, `AuditLog`, autorisations de suivi par rôle/livreur et `DeliveryTrackingHub` borné).
* `router.py` : couche HTTP/WebSocket mince exposant 19 endpoints (18 REST + 1 WebSocket) avec pagination bornée, `X-Total-Count`, filtres échappés `q`, rate-limiting IP fiable (`get_client_ip`) et session DB éphémère en WebSocket.

## 3. Modèles et migrations Alembic

1. **`DeliveryZone`** (`delivery_zones`) : `name` (`String(120)`, unique + index fonctionnel `uq_delivery_zones_name_lower` sur `lower(name)`), `fee >= 0` (`Numeric(12, 2)`), `estimated_minutes >= 0`, `is_active`.
2. **`Courier`** (`couriers`) : `user_id` (`FK users.id ON DELETE SET NULL`, unique, indexée), `full_name` (`String(150)`), `phone` (`String(30)`, unique, normalisé E.164), `vehicle_type` (`String(60)`), `is_active`.
3. **`Delivery`** (`deliveries`) : `order_id` (`FK orders.id ON DELETE CASCADE`, unique), `zone_id`, `courier_id`, `recipient_name`, `recipient_phone`, `address`, `zone`, `destination_latitude`, `destination_longitude`, `instructions`, `fee >= 0`, `scheduled_at`, `courier_name`, `status`, `delivery_pin`, `last_latitude`, `last_longitude`, `last_location_at`, `confirmed_at`, `proof_image_url`.

Migrations Alembic associées (`backend/migrations/versions/`) :
* `a2032dece385_initial_schema_with_constraints.py`
* `93771d8b3aea_courier_portal_and_realtime_tracking.py`
* `d9a3e7f52c18_whatsapp_min_delay_and_delivery_coords.py`
* `e5a7c1d39f24_delivery_zones_case_insensitive_name_index.py`

## 4. Endpoints REST et WebSocket exposés

### Zones tarifaires et livreurs
* `GET /api/deliveries/zones` : liste publique paginée (`X-Total-Count`) des seules zones actives.
* `GET /api/deliveries/zones/admin` (`deliveries:list`) : liste complète back-office (`active_only`, recherche échappée `q`, `X-Total-Count`).
* `POST /api/deliveries/zones`, `PATCH /api/deliveries/zones/{zone_id}`, `DELETE /api/deliveries/zones/{zone_id}` (`deliveries:zones:manage`) : gestion CRUD (suppression refusée en `409` si référencée par une livraison).
* `GET /api/deliveries/couriers`, `POST /api/deliveries/couriers`, `PATCH /api/deliveries/couriers/{courier_id}`, `DELETE /api/deliveries/couriers/{courier_id}` (`deliveries:couriers:manage`) : gestion livreurs (filtre `q`, validation E.164 et rôle `livreur`/`admin` actif sur `user_id`, suppression refusée en `409` si référencé).

### Back-office dispatch et portail livreur
* `GET /api/deliveries` (`deliveries:list`) : liste paginée (`X-Total-Count`, filtres `status_filter`, `courier_id`, `zone_id`, `order_id`, `q` échappé) avec masquage `delivery_pin` hors `admin`/`commercial`.
* `GET /api/deliveries/{delivery_id}` (`deliveries:list`) : détail complet avec masquage `delivery_pin` selon rôle.
* `PATCH /api/deliveries/{delivery_id}` (`deliveries:dispatch`) : affectation/désassignation livreur et transition contrôlée par `ALLOWED_DELIVERY_TRANSITIONS` sous verrou `FOR UPDATE`, `AuditLog` et diffusion WebSocket `updated`.
* `GET /api/deliveries/courier/mine` (`deliveries:courier:portal`) : tournée du livreur connecté (`CourierDeliveryOut` sans PIN, `X-Total-Count`).
* `POST /api/deliveries/{delivery_id}/start` (`deliveries:courier:portal`) : démarre la livraison (`en_cours`), passe la commande à `en_livraison_ou_retrait` et diffuse `started`.
* `POST /api/deliveries/{delivery_id}/location` (`deliveries:courier:portal`) : enregistre et diffuse en temps réel la position GPS (`location`) lorsque la livraison est `en_cours`.
* `POST /api/deliveries/{delivery_id}/confirm` (`deliveries:courier:portal`) : vérifie l'état de la livraison et de la commande puis le PIN en temps constant sous rate-limiting anti force brute (`429`), clôt la livraison (`livree`), met la commande à `livree_ou_retiree` et diffuse `delivered`.
* `POST /api/deliveries/{delivery_id}/fail` (`deliveries:courier:portal`) : déclare un échec de livraison (`echec`) avec motif obligatoire journalisé dans `AuditLog` et diffusé (`failed`).

### Suivi temps réel REST et WebSocket
* `GET /api/deliveries/order/{order_id}/tracking` : instantané unifié (`zone`, coordonnées destination et GPS livreur) pour le client propriétaire, l'invité (`guest_token` en temps constant sous rate-limit IP `get_client_ip`, anti-oracle) ou le personnel autorisé (un livreur ne suit que ses propres tournées).
* `WS /api/ws/deliveries/{order_id}` : flux temps réel libérant la session DB avant `while True`, authentification par premier message JSON sous timeout de 10 s (`token` JWT ou `guest_token`) et plafonds de connexions (`20` par commande, `500` global, code `1013`).

## 5. Tests et documentation

```bash
cd backend
.venv/bin/pytest -q tests/deliveries/
```

* Suites dédiées (`backend/tests/deliveries/`) : `test_courier_tracking.py`, `test_deliveries_security_and_websocket.py`, `test_deliveries_state_machine_and_integrity.py`, `test_deliveries_management_and_filters.py` (couverture mesurée du module : **96.8 %**, 789 / 815 instructions).
* Suites d'intégration associées : `tests/core/test_security_controls.py`, `tests/core/test_production_hardening.py`, `tests/tracking/test_behavior_and_guest_checkout.py`, `tests/orders/test_core_order_flow.py`.
* Inventaire exhaustif : `documentation/modules/inventaires/deliveries.md`.
