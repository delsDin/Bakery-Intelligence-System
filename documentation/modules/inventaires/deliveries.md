# Inventaire complet des fonctionnalités du module Livraisons (`deliveries`)

Ce document recense de manière exhaustive **l'ensemble des fonctionnalités intégrées** dans le module `backend/app/modules/deliveries/` ainsi que ses points d'intégration directs (`orders`, `customers`, `assistants_whatsapp`, `analytics_ml`, `catalog/media_router`, `core/rate_limit`).

## 1. Architecture modulaire, manifeste et permissions RBAC

1. **Manifeste déclaratif optionnel** (`backend/app/modules/deliveries/manifest.py`) : module nommé `deliveries`, marqué `required=False`, dépendant de `orders`, exposant le tag OpenAPI `Livraisons et Suivi GPS`, 1 routeur (`deliveries_router`) et 5 permissions granulaires.
2. **Garde globale d'activation de module** (`router.py`, `assistants_whatsapp`) :
   * Toutes les routes REST et WebSocket de `deliveries` portent `dependencies=[Depends(require_module("deliveries"))]` (retourne `404` si désactivé dans `DISABLED_MODULES`), doublé d'un contrôle explicite `module_registry.is_enabled("deliveries")` en entrée de WebSocket.
   * Les assistants client et WhatsApp (`assistant_service.py`, `llm_orchestrator.py`, `staff_commands_service.py`) conditionnent la lecture des zones, le comptage des livraisons en attente et les commandes livreur à `module_registry.is_enabled("deliveries")`.
3. **Matrice de 5 permissions RBAC granulaires** (`backend/app/modules/deliveries/permissions.py`) :
   * `deliveries:zones:manage` (`admin`) : créer, modifier et supprimer les zones tarifaires.
   * `deliveries:couriers:manage` (`admin`, `commercial`) : lister, créer, modifier et supprimer les profils livreurs.
   * `deliveries:list` (`admin`, `commercial`, `production`) : lister et consulter les livraisons ainsi que l'inventaire back-office des zones.
   * `deliveries:dispatch` (`admin`, `commercial`) : affecter/désassigner les livreurs et mettre à jour une livraison.
   * `deliveries:courier:portal` (`admin`, `livreur`) : consulter sa tournée, démarrer, remonter le GPS, confirmer par PIN ou déclarer un échec.

## 2. Modèle de données SQLAlchemy, contraintes DB et migrations Alembic

4. **Énumération `DeliveryStatus`** (`models.py`) : `en_attente` (`PENDING`), `assignee` (`ASSIGNED`), `en_cours` (`IN_TRANSIT`), `livree` (`DELIVERED`), `echec` (`FAILED`).
5. **Table `delivery_zones` (`DeliveryZone`)** (`models.py`) :
   * Colonnes : `id`, `name` (`String(120)`, unique, indexée), `fee` (`Numeric(12, 2)`, défaut `0.00`), `estimated_minutes` (`Integer`, défaut `45`), `is_active` (`Boolean`, défaut `True`), horodatage `TimestampMixin`.
   * Contraintes : `fee >= 0`, `estimated_minutes >= 0`, et index unique fonctionnel insensible à la casse `uq_delivery_zones_name_lower` sur `lower(name)`.
6. **Table `couriers` (`Courier`)** (`models.py`) :
   * Colonnes : `id`, `user_id` (`FK users.id ON DELETE SET NULL`, unique, nullable, indexée), `full_name` (`String(150)`), `phone` (`String(30)`, unique, indexée), `vehicle_type` (`String(60)`, nullable), `is_active` (`Boolean`, défaut `True`), horodatage `TimestampMixin`.
7. **Table `deliveries` (`Delivery`)** (`models.py`) :
   * Relations et clés étrangères : `id`, `order_id` (`FK orders.id ON DELETE CASCADE`, unique, indexée), `zone_id` (`FK delivery_zones.id ON DELETE SET NULL`, indexée), `courier_id` (`FK couriers.id ON DELETE SET NULL`, indexée), relation `order`.
   * Destinataire et tarification : `recipient_name` (`String(150)`), `recipient_phone` (`String(30)`), `address` (`String(255)`), `zone` (`String(100)`), `destination_latitude` (`Float`), `destination_longitude` (`Float`), `instructions` (`Text`), `fee` (`Numeric(12, 2)`, contrainte `fee >= 0`), `scheduled_at` (`DateTime(timezone=True)`), `courier_name` (`String(120)`), `status`.
   * Remise sécurisée et suivi GPS : `delivery_pin` (`String(10)`), `last_latitude`, `last_longitude`, `last_location_at`, `confirmed_at`, `proof_image_url` (`String(500)`).
8. **Migrations Alembic associées** (`backend/migrations/versions/`) :
   * `a2032dece385_initial_schema_with_constraints.py` : tables `delivery_zones`, `couriers`, `deliveries` et contraintes de positivité.
   * `93771d8b3aea_courier_portal_and_realtime_tracking.py` : `couriers.user_id`, `delivery_pin`, coordonnées GPS temps réel, `confirmed_at` et `proof_image_url`.
   * `d9a3e7f52c18_whatsapp_min_delay_and_delivery_coords.py` : `destination_latitude` et `destination_longitude` sur `deliveries`.
   * `e5a7c1d39f24_delivery_zones_case_insensitive_name_index.py` : déduplication et création de l'index unique fonctionnel `uq_delivery_zones_name_lower`.

## 3. Schémas Pydantic, bornes PostgreSQL et étanchéité des réponses

9. **Validation stricte des entrées** (`schemas.py`) :
   * `DeliveryZoneCreate` / `DeliveryZoneUpdate` : `name` nettoyé `.strip()` (`2..120`), `fee` (`0..1 000 000.00`), `estimated_minutes` (`0..10 080`), rejet en `422` des `null` explicites sur `name`, `fee`, `estimated_minutes` et `is_active`.
   * `CourierCreate` / `CourierUpdate` : `user_id > 0`, `full_name` nettoyé `.strip()` (`2..150`), `phone` validé et normalisé E.164 (`validate_e164_phone`), `vehicle_type` nettoyé (`<= 60`), rejet en `422` des `null` explicites sur `full_name`, `phone` et `is_active` (autorise `user_id=None` et `vehicle_type=None`).
   * `DeliveryUpdate` : `courier_id > 0` (ou `None` pour désassigner), `courier_name <= 120`, rejet en `422` de `status=null`.
   * `LocationUpdateRequest` : `latitude` (`-90..90`), `longitude` (`-180..180`) avec contrôle `math.isfinite` (rejette `NaN` et infini).
   * `DeliveryConfirmRequest` : `pin` (`4..10` caractères), `proof_image_url <= 500` validé par `validate_safe_image_url`.
   * `DeliveryFailRequest` : `reason` nettoyé `.strip()` (`3..500` caractères utiles).
10. **Étanchéité et cohérence des schémas de sortie** (`schemas.py`, `service.py`) :
    * `DeliveryOut` : expose `destination_latitude` et `destination_longitude` ; via `serialize_staff_delivery()`, `delivery_pin` est masqué à `None` en réponse (sans muter la base) pour tout rôle hors `admin` et `commercial` (notamment `production`).
    * `CourierDeliveryOut` : vue dédiée au portail livreur exposant `destination_latitude`/`destination_longitude` sans jamais inclure `delivery_pin`.
    * `TrackingSnapshotOut` : contrat unifié entre REST et WebSocket incluant `event`, `delivery_id`, `order_id`, `status`, `courier_name`, `zone`, `destination_latitude`, `destination_longitude`, `latitude`, `longitude`, `last_location_at`, `confirmed_at` et `proof_image_url`.

## 4. Gestion des zones tarifaires et des livreurs

11. **Zones publiques et back-office** (`router.py`, `service.py`) :
    * `GET /api/deliveries/zones` : accès public retournant uniquement les zones actives (`is_active=True`), paginé (`skip >= 0`, `limit 1..200`, en-tête `X-Total-Count`).
    * `GET /api/deliveries/zones/admin` (`deliveries:list`) : liste back-office complète filtrable par `active_only` et recherche textuelle échappée `q` (`X-Total-Count`).
    * `POST /api/deliveries/zones` et `PATCH /api/deliveries/zones/{zone_id}` (`deliveries:zones:manage`) : unicité insensible à la casse (`func.lower(DeliveryZone.name)`), verrou `FOR UPDATE`, capture `IntegrityError` -> `409 Conflict` et journalisation `AuditLog`.
    * `DELETE /api/deliveries/zones/{zone_id}` (`deliveries:zones:manage`) : suppression sous verrou `FOR UPDATE` (`204 No Content`, `AuditLog`) uniquement si aucune livraison ne la référence (`409 Conflict` sinon).
12. **Gestion des profils livreurs** (`router.py`, `service.py`) :
    * `GET /api/deliveries/couriers` (`deliveries:couriers:manage`) : liste paginée (`X-Total-Count`) filtrable par `active_only` et recherche échappée `q` (nom, téléphone, type de véhicule).
    * `POST /api/deliveries/couriers` et `PATCH /api/deliveries/couriers/{courier_id}` (`deliveries:couriers:manage`) : contrôle d'unicité du téléphone E.164 (`409`), vérification sur `user_id` que le compte existe (`404`), est actif (`400`), possède le rôle `livreur` ou `admin` (`400`) et n'est pas déjà lié (`409`), verrou `FOR UPDATE`, capture `IntegrityError` (`409`) et `AuditLog`.
    * `DELETE /api/deliveries/couriers/{courier_id}` (`deliveries:couriers:manage`) : suppression sous verrou `FOR UPDATE` (`204 No Content`, `AuditLog`) uniquement si aucune livraison ne lui est rattachée (`409 Conflict` sinon).

## 5. Back-office dispatch, machine à états et portail livreur

13. **Consultation back-office des livraisons** (`GET /api/deliveries`, `GET /api/deliveries/{delivery_id}`, `deliveries:list`) :
    * Liste paginée (`X-Total-Count`) filtrable par `status_filter`, `courier_id`, `zone_id`, `order_id` et recherche textuelle échappée `q` (destinataire, téléphone, adresse, zone, livreur).
    * Détail `GET /api/deliveries/{delivery_id}` (`404` si absente), avec masquage systématique de `delivery_pin` hors `admin` et `commercial`.
14. **Machine à états stricte et dispatch** (`PATCH /api/deliveries/{delivery_id}`, `deliveries:dispatch`) :
    * Verrou SQL `.with_for_update()`, table `ALLOWED_DELIVERY_TRANSITIONS` (`en_attente -> {assignee, en_cours, echec}`, `assignee -> {en_attente, en_cours, echec}`, `en_cours -> {livree, echec}`, `echec -> {en_attente, assignee}`, `livree -> terminal`).
    * Refus (`400`) sur livraison déjà `livree`, commande `annulee`/`refusee`, ou passage direct à `livree` sans `/confirm`.
    * Affectation d'un livreur actif (`404` sinon) passant `en_attente`/`echec` vers `assignee` ; désassignation `courier_id=null` (interdite si `en_cours`) effaçant `courier_name` et repassant `assignee` en `en_attente`.
    * Passage en `en_cours` exigeant une commande `prete` ou `en_livraison_ou_retrait` et synchronisant `OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP` via `order_service.transition_order_status(..., commit=False)`.
    * Enregistrement `AuditLog` (`update_delivery`) et diffusion WebSocket `event="updated"`.
15. **Portail livreur mobile** (`deliveries:courier:portal`) :
    * Isolation stricte par livreur actif (`assert_courier_owns_delivery` : seul l'`admin` ou le livreur actif assigné peut agir, sinon `403`).
    * `GET /api/deliveries/courier/mine` : tournées assignées filtrables par `status_filter`, paginées (`X-Total-Count`), sans exposer le PIN.
    * `POST /api/deliveries/{delivery_id}/start` : verrou `FOR UPDATE`, exige livraison `en_attente`/`assignee` et commande `prete`/`en_livraison_ou_retrait`, passe en `en_cours`, synchronise la commande, écrit `AuditLog` et diffuse `started`.
    * `POST /api/deliveries/{delivery_id}/location` : verrou `FOR UPDATE`, autorisé uniquement si `status == en_cours`, met à jour `last_latitude`, `last_longitude`, `last_location_at` et diffuse `location`.
    * `POST /api/deliveries/{delivery_id}/confirm` : verrou `FOR UPDATE`, refuse `livree`/`echec`, refuse toute commande `annulee`/`refusee` ou non prête, refuse `delivery_pin IS NULL`, vérifie le PIN en temps constant (`hmac.compare_digest`) sous rate-limit `delivery_pin:{id}` (`429`), clôt la livraison (`livree`, `confirmed_at`, `proof_image_url`), transitionne la commande vers `livree_ou_retiree` via `order_service.transition_order_status`, journalise `AuditLog` et diffuse `delivered`.
    * `POST /api/deliveries/{delivery_id}/fail` : verrou `FOR UPDATE`, autorisé sur `assignee`/`en_cours` (commande non clôturée ni annulée), passe la livraison en `echec`, enregistre le motif dans `AuditLog` (`fail_delivery`) et diffuse `failed`.
16. **Cohérence avec les commandes livreur WhatsApp** (`assistants_whatsapp/staff_commands_service.py`) :
    * Garde `module_registry.is_enabled("deliveries")`, profil `Courier.is_active=True`, verrou `FOR UPDATE` et contrôles de statut alignés sur `/start` et `/confirm`.

## 6. Suivi GPS temps réel REST et WebSocket

17. **Suivi REST sécurisé** (`GET /api/deliveries/order/{order_id}/tracking`) :
    * Authentification invité (`guest_token` vérifié en temps constant `hmac.compare_digest`) sous `guest_order_rate_limiter` indexé par `get_client_ip(request)` (`TRUSTED_PROXY_HOSTS`), sans oracle d'existence (`403` uniforme).
    * Authentification JWT : `401` si absent (avant lecture DB), client limité à ses commandes, livreur limité à ses livraisons actives, `admin`/`commercial`/`production` autorisés sur toutes les commandes (`404` si absente), `stocks_finances` refusé (`403`).
18. **Suivi WebSocket temps réel scalable** (`WS /api/ws/deliveries/{order_id}`, `DeliveryTrackingHub`) :
    * Session SQLAlchemy éphémère (`_websocket_db_session`) fermée immédiatement après l'authentification et la construction du snapshot initial, avant la boucle `while True` (zéro fuite de connexion du pool PostgreSQL).
    * Authentification par premier message JSON sous timeout de 10 s (`{"type": "auth", "token": "..."}` ou `{"type": "auth", "guest_token": "..."}`) ou paramètres de requête (`token`, `guest_token`) avec rate-limit IP `get_client_ip(websocket)` pour les invités.
    * Capacité bornée par `DeliveryTrackingHub` (`max_connections_per_order=20`, `max_total_connections=500`, refus `1013` Try Again Later) et nettoyage automatique des sockets fermés lors des `broadcast`.

## 7. Couverture automatisée et qualité

19. **Suites de tests dédiées** (`backend/tests/deliveries/`) :
    * `test_courier_tracking.py` : cycle complet livreur, PIN 6 chiffres, GPS live WebSocket et isolement clients.
    * `test_deliveries_security_and_websocket.py` : masquage PIN pour `production`, séparation `/zones` vs `/zones/admin`, cloisonnement GPS entre livreurs et rôles, anti-oracle, anti-spoofing `X-Forwarded-For`, libération immédiate de session DB en WebSocket, auth invité WS, timeout `auth` et plafond `1013`.
    * `test_deliveries_state_machine_and_integrity.py` : machine à états `/confirm` et `PATCH`, désassignation propre, rejet des `null` et bornes PostgreSQL, unicité `lower(name)`, validation rôle livreur actif, garde `deliveries` désactivé dans les assistants et commandes WhatsApp livreur.
    * `test_deliveries_management_and_filters.py` : `GET /{id}`, coordonnées destination et `zone` unifiée, filtres `q` échappés et par IDs, `POST /{id}/fail`, `DELETE` sécurisés sur zones et livreurs, `IntegrityError` -> `409` et nettoyage sockets morts du hub.
    * Couverture mesurée sur `backend/app/modules/deliveries/` : **96.8 %** (789 / 815 instructions exécutables, dont `manifest.py` et `permissions.py` à 100.0 %, `models.py` à 98.2 %, `service.py` à 97.7 %, `schemas.py` à 97.3 % et `router.py` à 93.4 %).

