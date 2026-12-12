# Inventaire complet des fonctionnalités du module Clients et Notifications (`customers`)

Ce document recense de manière exhaustive **l'ensemble des fonctionnalités intégrées** dans le module `backend/app/modules/customers/` ainsi que ses points d'intégration directs (`core_auth`, `orders`, `deliveries`, `analytics_ml`, `assistants_whatsapp`, `tracking`).

## 1. Architecture modulaire, manifeste et permissions RBAC

1. **Manifeste déclaratif obligatoire** (`backend/app/modules/customers/manifest.py`) : module nommé `customers`, marqué `required=True`, dépendant de `core_auth`, exposant 2 tags OpenAPI (`Clients` et `Notifications`) et 2 routeurs (`customers_router` et `notifications_router`).
2. **Matrice de 4 permissions RBAC granulaires** (`backend/app/modules/customers/permissions.py`) :
   * `customers:read` (`admin`, `commercial`) : rechercher et consulter les fiches clients et leurs adresses.
   * `customers:write` (`admin`, `commercial`) : créer, modifier, anonymiser les fiches clients et gérer leurs adresses en back-office.
   * `customers:notifications:read` (`admin`, `commercial`) : consulter l'historique des notifications clients et l'état opérationnel des canaux.
   * `customers:notifications:send` (`admin`, `commercial`) : créer, envoyer manuellement et relancer des notifications.
3. **Découplage vis-à-vis des modules optionnels** :
   * `GET /api/customers/me/recommendations` est protégé par `require_module("analytics_ml")` avec import paresseux de `ml_service`.
   * Les appels à `whatsapp_service` dans `notification_service.py` vérifient `module_registry.is_enabled("assistants_whatsapp")` avant exécution.

## 2. Modèle de données SQLAlchemy, contraintes DB et migrations Alembic

4. **Table `customers` (`Customer`)** (`customer_models.py`) :
   * Champs : `id`, `first_name`, `last_name`, `phone` (unique E.164), `email` (nullable, unique), `password_hash`, `phone_verified_at`, `token_version`, `referral_code` (unique), `wallet_balance` (`Numeric(12, 2)`, contrainte `CHECK wallet_balance >= 0`), `preferences`, `preferred_channel`, `marketing_opt_in`, `whatsapp_opt_in`, `notes`, `is_active`, horodatage `TimestampMixin`.
   * **Index unique SQL fonctionnel insensible à la casse** : `uq_customers_email_lower` sur `lower(email) WHERE email IS NOT NULL` (PostgreSQL et SQLite).
   * Relations `addresses` (`lazy="selectin"`, `cascade="all, delete-orphan"`) et `orders`.
5. **Table `customer_addresses` (`CustomerAddress`)** (`customer_models.py`) :
   * Champs : `id`, `customer_id` (`FK customers.id ON DELETE CASCADE`), `label`, `street`, `district`, `city`, `instructions`, `latitude`, `longitude`, `is_default`, horodatage `TimestampMixin`.
   * **Index unique partiel SQL** : `uq_customer_addresses_one_default` sur `customer_id WHERE is_default = true/1` (PostgreSQL et SQLite), garantissant au plus une adresse par défaut par client.
6. **Table `notifications` (`Notification`)** (`notification_models.py`) :
   * Champs : `id`, `customer_id` (`FK customers.id ON DELETE CASCADE`, nullable), `order_id` (`FK orders.id ON DELETE SET NULL`, nullable), `channel` (`NotificationChannel` : `in_app`, `email`, `whatsapp`, `sms`), `title` (`String(160)`), `message` (`Text`), `status` (`NotificationStatus` : `envoye`, `echec`, `simule`, `en_cours`, `livre`, `lu`), `retry_count` (`Integer`, défaut `0`), `external_message_id` (unique), `error_detail`, horodatage `TimestampMixin`.
7. **Chaîne de migrations Alembic dédiées** (`backend/migrations/versions/`) :
   * `d2a9c4f18e73_customer_phone_verified_at.py` : ajout de `phone_verified_at` sur `customers`.
   * `e3b7d5a29f41_normalize_customer_phones_e164.py` : normalisation E.164 des téléphones existants et création de `uq_customers_email_lower`.
   * `f4c8e6b31a92_customers_p2_addresses_prefs_and_notifs.py` : ajout de `preferred_channel`, `marketing_opt_in`, `whatsapp_opt_in` sur `customers`, `latitude`/`longitude`/`uq_customer_addresses_one_default` sur `customer_addresses`, et `retry_count` sur `notifications`.

## 3. Normalisation canonique, validation Pydantic et étanchéité des données

8. **Normalisation et validation téléphonique E.164 stricte** (`app/core/security.py`, `DEFAULT_COUNTRY_CODE="229"`) : transforme toutes les variantes locales (`97 00 00 01`, `22997000001`, `00229 97000001`, `+229 97 00 00 01`) en un unique identifiant `+22997000001`, préserve les numéros internationaux étrangers (`+33...`, `0033...`) et valide `^\+\d{8,15}$` (`422` si invalide ou trop long).
9. **Séparation stricte `CustomerSelfOut` / `CustomerOut`** (`schemas.py`) :
   * `CustomerSelfOut` : utilisé par `GET /api/auth/customer/me` et `PATCH /api/customers/me`, exclut systématiquement le champ interne `notes`.
   * `CustomerOut(CustomerSelfOut)` et `CustomerDetailOut(CustomerOut)` : réservés au back-office staff (`total_spent` en `Decimal`).
10. **Validation stricte anti-500** (`schemas.py`) :
    * Rejet des `null` explicites (`422`) sur les champs non nullables (`CustomerUpdate`, `CustomerSelfUpdate`, `CustomerAddressUpdate`).
    * Bornes de longueur (`first_name`/`last_name` `1..100`, `street` `1..255`, `title` `1..160`, `message` `1..4000`, `latitude` `-90..90`, `longitude` `-180..180`), rejet des chaînes vides composées d'espaces et normalisation e-mail en minuscules.
    * Schémas de sortie `CustomerAddressOut` et `NotificationOut` découplés des validateurs d'entrée.

## 4. Sécurité critique : anti-prise de contrôle OTP et masquage des secrets

11. **Protection OTP avant rattachement d'une fiche client existante** (`core_auth/auth_router.py`, `core/security.py`) :
    * `POST /api/auth/customer/claim/request` : limité en débit par IP (derrière proxies de confiance) ET globalement par numéro, génère un code OTP à 6 chiffres et un jeton JWT à structure identique sans ID client (`sub=jti`, `ph`, `oh`) empêchant toute énumération.
    * `POST /api/auth/customer/register` : rejette un compte désactivé (`403`), refuse (`403`) tout rattachement sans OTP sur une fiche existante sans mot de passe, limite les tentatives OTP globalement par numéro et par `jti`, vérifie l'unicité e-mail (`409`) et renseigne `phone_verified_at` après validation. `password-reset/request` est restreint aux clients ayant déjà un mot de passe (`password_hash IS NOT NULL`).
12. **Masquage systématique des secrets dans `notifications.message`** (`notification_service.py`) :
    * Paramètre `sensitive_body` sur `send_notification()` et `_notify_customer_multichannel()` : le contenu sensible (jeton de réinitialisation de mot de passe, code OTP, code PIN de livraison) est transmis uniquement au fournisseur externe ; seul un message masqué est persisté en base.
13. **Cloisonnement des notifications internes staff** (`notifications_router.py`) : `GET /api/notifications` filtre automatiquement `Notification.customer_id.is_not(None)` pour tout utilisateur ne possédant pas le rôle `admin`.

## 5. Gestion CRM clients, profil autonome et droit à l'oubli RGPD (`customers_router.py`)

14. **Recherche back-office paginée des clients** (`GET /api/customers`, `customers:read`) : recherche sur `first_name`, `last_name` et `phone` avec échappement des jokers SQL `LIKE` (`\`, `%`, `_`), pagination bornée (`skip >= 0`, `limit 1..200`) et en-tête `X-Total-Count`.
15. **Création et mise à jour de fiche client** (`POST /api/customers`, `PATCH /api/customers/{customer_id}`, `customers:write`) : unicité téléphone E.164 et e-mail insensible à la casse, capture atomique `IntegrityError` (`409 Conflict`) et journalisation `AuditLog` (`create_customer`, `update_customer`).
16. **Fiche client enrichie** (`GET /api/customers/{customer_id}`, `customers:read`) : retourne `orders_count`, `total_spent` (`Decimal`) et `last_order_at` sur les commandes non annulées/refusées.
17. **Profil client autonome** (`PATCH /api/customers/me`, client authentifié) : mise à jour de `first_name`, `last_name`, `email`, `preferences`, `preferred_channel`, `marketing_opt_in`, `whatsapp_opt_in`, avec réponse `CustomerSelfOut`.
18. **Recommandations personnalisées** (`GET /api/customers/me/recommendations`, client authentifié, module `analytics_ml` actif) : retourne jusqu'à 20 produits recommandés pour le client.
19. **Droit à l'oubli RGPD complet** :
    * `DELETE /api/customers/me` (client autonome) et `DELETE /api/customers/{customer_id}/anonymize` (`customers:write`).
    * Anonymise les données personnelles (`first_name`, `last_name`, `phone="anon:<id>"`, `email=None`, `password_hash=None`, `preferences=None`, `notes=None`, `is_active=False`), anonymise les PII des livraisons associées (`recipient_name`, `recipient_phone`, `address`, `instructions`, GPS) et les commentaires d'avis (`ProductReview.comment`), incrémente `token_version` (révocation immédiate de toutes les sessions), supprime adresses, notifications, favoris, segments et traces assistant, détache les événements comportementaux et journalise `anonymize_customer` dans `AuditLog`.

## 6. Carnet d'adresses client et back-office (`customers_router.py`)

20. **CRUD complet côté client** : `GET /api/customers/me/addresses`, `POST /api/customers/me/addresses`, `PATCH /api/customers/me/addresses/{address_id}`, `DELETE /api/customers/me/addresses/{address_id}`, strictement cloisonnés sur `customer.id`.
21. **CRUD complet côté personnel** : `GET` (`customers:read`), `POST`, `PATCH`, `DELETE` (`customers:write`) sur `/api/customers/{customer_id}/addresses`, avec journalisation `AuditLog` (`create_customer_address`, `update_customer_address`, `delete_customer_address`).
22. **Garanties d'intégrité du carnet** : limite maximale de 20 adresses par client (`400`), bascule automatique garantissant au plus une adresse `is_default=True` (renforcée en base par `uq_customer_addresses_one_default`) et support optionnel des coordonnées GPS (`latitude`, `longitude`).

## 7. Dispatcher de notifications, outbox post-commit et reprise (`notifications_router.py`, `notification_service.py`)

23. **Consultation des notifications et état des canaux** :
    * `GET /api/notifications/customer/mine` : historique paginé du client connecté.
    * `GET /api/notifications/channels-status` (`customers:notifications:read`) : état et mode (`live`, `simule`, `desactive`) des 4 canaux sans secret.
    * `GET /api/notifications` (`customers:notifications:read`) : filtres `channel`, `status` (validé par `NotificationStatus`), `customer_id`, `order_id`, pagination bornée et en-tête `X-Total-Count`.
24. **Envoi manuel sécurisé** (`POST /api/notifications`, `customers:notifications:send`) : limite de débit (`notification_send_rate_limiter`, 60 envois / 60 s par staff -> `429`), contrôle préalable d'existence des clés étrangères `customer_id` et `order_id` (`404`), exécution via `BackgroundTasks` et journalisation `send_notification_manual` dans `AuditLog`.
25. **Relance fiable des échecs** (`POST /api/notifications/{notification_id}/retry`, `customers:notifications:send`) : soumise au rate limiter, verrouillée (`with_for_update`), réservée aux admins pour les notifications internes (`customer_id IS NULL`), refuse (`400`) les messages masqués (reset/OTP/PIN) et au-delà de `5` relances (`MAX_NOTIFICATION_RETRIES`), reste en `echec` en production si le canal est désactivé, vérifie l'unicité et tronque `external_message_id` à 128 car., transmet `prefer_whatsapp_template` pour WhatsApp hors fenêtre 24 h et journalise `retry_notification` dans `AuditLog`.
26. **Outbox post-commit asynchrone** : les notifications déclenchées dans une transaction ouverte (`commit=False`) sont enregistrées en `en_cours` et déclenchées via `after_commit` dans un `ThreadPoolExecutor` (et annulées automatiquement sur `after_rollback`), évitant toute latence réseau transactionnelle ou notification fantôme. Toute exception imprévue dans un fournisseur bascule proprement le statut en `echec`.
27. **Routage sur un seul canal externe préféré** : `_select_best_external_channel()` envoie systématiquement `in_app` et sélectionne au plus un canal externe actif selon `customer.preferred_channel` et `customer.whatsapp_opt_in` (priorité par défaut : `WhatsApp` -> `SMS` -> `Email`, ou aucun canal externe si `preferred_channel="in_app"`).
28. **Événements métier automatiques** : `notify_order_created`, `notify_order_status_changed`, `notify_password_reset`, `notify_phone_claim_otp`.

## 8. Couverture de tests automatisés

29. **5 suites dédiées dans `backend/tests/customers/`** :
    * `test_notification_dispatcher.py` : état canaux, mode simulé, SMTP, HTTP API, SMS, retry, événements métier.
    * `test_customers_p0_security.py` : non-persistance des jetons reset / PIN / OTP, blocage escalade commercial, flux OTP complet, masquage `notes` dans `CustomerSelfOut`.
    * `test_customers_p1_integrity_and_outbox.py` : normalisation E.164, 409 doublons, 422 `null` explicites, outbox post-commit + rollback, résilience exception provider, `AuditLog`.
    * `test_customers_p2_addresses_prefs_and_notifs.py` : bornes, échappement `LIKE`, FK 404, adresses défaut unique / `PATCH` / GPS / CRUD staff, canal préféré unique, retry prod, rate limit `429`.
    * `test_customers_p3_rgpd_and_decoupling.py` : anonymisation RGPD client et staff (révocation sessions + conservation commandes), en-tête `X-Total-Count`, découplage `analytics_ml`.

