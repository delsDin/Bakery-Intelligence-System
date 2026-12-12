# Module `customers` : Clients, Carnet d'Adresses et Notifications Multi-Canaux

## 1. Vue d'ensemble et périmètre

* **Type de module** : Obligatoire (`required=True`).
* **Dépendances** : `core_auth` (intégrations optionnelles gardées dynamiquement avec `analytics_ml` et `assistants_whatsapp`).
* **Objectif** : Centraliser le fichier client CRM (web, boutique, WhatsApp, commande invité), son carnet d'adresses géolocalisé, ses préférences et consentements de canal, le droit à l'oubli RGPD et le dispatcher multi-canaux (In-App, Email, SMS, WhatsApp) en mode post-commit asynchrone.
* **Permissions RBAC** (`permissions.py`) :
  * `customers:read` (`admin`, `commercial`) : rechercher et consulter les fiches clients et leurs adresses.
  * `customers:write` (`admin`, `commercial`) : créer, modifier, anonymiser les fiches clients et gérer leurs adresses.
  * `customers:notifications:read` (`admin`, `commercial`) : consulter l'historique des notifications clients et l'état des canaux.
  * `customers:notifications:send` (`admin`, `commercial`) : envoyer manuellement ou relancer des notifications.

## 2. Structure des fichiers du module

* `manifest.py` : déclaration du module obligatoire `customers`, des 2 tags OpenAPI (`Clients`, `Notifications`), des permissions et des routeurs.
* `permissions.py` : définition des 4 permissions granulaires `customers:*`.
* `customer_models.py` : modèles `Customer` (normalisation E.164, `phone_verified_at`, préférences/consentements de canal, index unique `uq_customers_email_lower`) et `CustomerAddress` (GPS `latitude`/`longitude`, index unique partiel `uq_customer_addresses_one_default`).
* `notification_models.py` : modèles `Notification`, `NotificationChannel`, `NotificationStatus` et compteur `retry_count`.
* `models.py` : ré-export centralisé des modèles du module.
* `schemas.py` : schémas Pydantic avec séparation `CustomerSelfOut` (sans `notes` internes) / `CustomerOut` (staff), `CustomerDetailOut` (`total_spent` en `Decimal`), bornes strictes, anti-`null` explicite (`422`) et schémas d'adresses et notifications découplés.
* `customers_router.py` : endpoints `/api/customers/*` (CRM, profil autonome, anonymisation RGPD, carnet d'adresses client et staff, recommandations gardées par `analytics_ml`).
* `notifications_router.py` : endpoints `/api/notifications/*` (historique client/staff avec `X-Total-Count`, état canaux, envoi manuel limité en débit avec contrôle FK, retry).
* `notification_service.py` : dispatcher Email (SMTP / HTTP), SMS HTTP et WhatsApp Cloud API, outbox post-commit asynchrone (`after_commit`/`after_rollback` + `ThreadPoolExecutor`), routage sur un seul canal externe préféré et masquage des secrets (`sensitive_body`).

## 3. Modèles et migrations Alembic

1. **`Customer`** (`customers`) : `first_name`, `last_name`, `phone` (E.164 unique), `email` (index unique insensible à la casse `uq_customers_email_lower`), `password_hash`, `phone_verified_at`, `token_version`, `referral_code`, `wallet_balance >= 0`, `preferences`, `preferred_channel`, `marketing_opt_in`, `whatsapp_opt_in`, `notes`, `is_active`.
2. **`CustomerAddress`** (`customer_addresses`) : `customer_id`, `label`, `street`, `district`, `city`, `instructions`, `latitude`, `longitude`, `is_default` + index unique partiel `uq_customer_addresses_one_default`.
3. **`Notification`** (`notifications`) : `customer_id`, `order_id`, `channel`, `title`, `message` (toujours sans secret en clair), `status` (`NotificationStatus`), `retry_count`, `external_message_id`, `error_detail`.

Migrations Alembic associées (`backend/migrations/versions/`) :
* `d2a9c4f18e73_customer_phone_verified_at.py`
* `e3b7d5a29f41_normalize_customer_phones_e164.py`
* `f4c8e6b31a92_customers_p2_addresses_prefs_and_notifs.py`

## 4. Endpoints REST exposés

### Clients, profil et anonymisation (`/api/customers`)
* `GET /api/customers` (`customers:read`) : recherche paginée (jokers `LIKE` échappés, `skip >= 0`, `limit 1..200`, en-tête `X-Total-Count`).
* `POST /api/customers` (`customers:write`) : création fiche client (`409` téléphone ou e-mail insensible à la casse, `AuditLog`).
* `GET /api/customers/{customer_id}` (`customers:read`) : fiche enrichie avec `orders_count`, `total_spent` (`Decimal`) et `last_order_at`.
* `PATCH /api/customers/{customer_id}` (`customers:write`) : mise à jour partielle (`422` sur `null` explicite, `409` e-mail, `AuditLog`).
* `DELETE /api/customers/{customer_id}/anonymize` (`customers:write`) : anonymisation RGPD back-office (`AuditLog`).
* `PATCH /api/customers/me` (client) : mise à jour autonome du profil et des préférences/consentements (réponse `CustomerSelfOut` sans `notes`). La lecture du profil est sur `GET /api/auth/customer/me` (`CustomerSelfOut`).
* `DELETE /api/customers/me` (client) : droit à l'oubli autonome (anonymisation PII, suppression adresses/notifications et révocation immédiate des sessions).
* `GET /api/customers/me/recommendations` (client, requiert le module `analytics_ml`) : recommandations personnalisées.

### Carnet d'adresses (`/api/customers/me/addresses` et `/api/customers/{id}/addresses`)
* `GET` / `POST` / `PATCH /{address_id}` / `DELETE /{address_id}` : CRUD complet client et back-office, limite de 20 adresses par client, coordonnées GPS optionnelles et bascule atomique de l'adresse par défaut unique.

### Notifications (`/api/notifications`)
* `GET /api/notifications/customer/mine` (client) : historique paginé des notifications du client connecté.
* `GET /api/notifications/channels-status` (`customers:notifications:read`) : état opérationnel des 4 canaux sans secret.
* `GET /api/notifications` (`customers:notifications:read`) : liste paginée filtrable par `channel`, `status` (`NotificationStatus`), `customer_id`, `order_id` avec en-tête `X-Total-Count` (notifications staff sans `customer_id` réservées aux `admin`).
* `POST /api/notifications` (`customers:notifications:send`) : envoi manuel sous rate limiting (`60` req/min), contrôle FK (`404`) et `AuditLog`.
* `POST /api/notifications/{notification_id}/retry` (`customers:notifications:send`) : relance d'un échec sous rate limiting (max 5 relances, interdit sur notifications masquées et notifications staff pour non-admins), incrément `retry_count`, cohérence prod/dev et `AuditLog`.

## 5. Règles métier et sécurité clés

* **Zéro secret persisté en base** : les jetons de réinitialisation de mot de passe, codes OTP et PIN de livraison sont transmis uniquement au fournisseur externe via `sensitive_body` et masqués dans `notifications.message`.
* **Rattachement protégé par OTP** : revendiquer une fiche client créée sans mot de passe (boutique, WhatsApp, invité) exige un OTP temporaire envoyé via `POST /api/auth/customer/claim/request` et validé lors de `POST /api/auth/customer/register`.
* **Normalisation E.164 stricte** : tous les numéros sont normalisés et validés en `^\+\d{8,15}$` via `DEFAULT_COUNTRY_CODE` (`229` par défaut).
* **Pagination CORS** : l'en-tête `X-Total-Count` est explicitement exposé par `CORSMiddleware`.
* **Outbox post-commit asynchrone** : les notifications automatiques ne bloquent pas les transactions SQL et sont annulées automatiquement en cas de `rollback`.
* **Respect du canal préféré et opt-in** : un seul canal externe actif est sollicité (selon `preferred_channel` et `whatsapp_opt_in`) en complément du canal `in_app`.

## 6. Tests et documentation

```bash
cd backend
.venv/bin/pytest -q tests/customers/ tests/core_auth/ tests/tracking/
```

* Suites de tests : `backend/tests/customers/test_notification_dispatcher.py`, `test_customers_p0_security.py`, `test_customers_p1_integrity_and_outbox.py`, `test_customers_p2_addresses_prefs_and_notifs.py`, `test_customers_p3_rgpd_and_decoupling.py`.
* Inventaire exhaustif : `documentation/modules/inventaires/customers.md`.
