# Fiche de besoin métier : Adaptateur Mobile Money opérateur et agrégateur

## 1. Identité et activation du module

* **Nom technique** : Extension du module optionnel `payments` (`backend/app/modules/payments/provider_service.py` et `router.py`)
* **Nom fonctionnel** : Initiation de paiement Mobile Money et réconciliation automatique par webhook signé
* **Caractère** : Optionnel activable (rattaché au module `payments`, mode `simule` par défaut tant que `MOBILE_MONEY_ENABLED=false`)
* **Dépendances déclarées** : `orders`, `payments`, `customers` (notifications)

## 2. Besoins métier et objectifs

* **Problème résolu pour l'atelier** : jusqu'ici, les paiements Mobile Money exigeaient une saisie manuelle par le personnel après vérification visuelle du SMS reçu. L'atelier a besoin d'un flux d'initiation directe (client connecté, invité ou staff) et d'une confirmation automatique sécurisée par webhook agrégateur/opérateur (FedaPay, Kkiapay, MTN MoMo, Moov Money, Wave).
* **Acteurs concernés** : Clients connectés, Clients invités (munis de `guest_access_token`), Personnel (`admin`, `commercial`, `stocks_finances`), Agrégateur Mobile Money (webhook).
* **Périmètre inclus** :
  * Abstraction légère `MobileMoneyProvider` configurable par variables d'environnement (`MOBILE_MONEY_PROVIDER`, `MOBILE_MONEY_API_URL`, `MOBILE_MONEY_API_KEY`, `MOBILE_MONEY_WEBHOOK_SECRET`, `MOBILE_MONEY_CURRENCY`).
  * Initiation de paiement créant un `Payment(status=en_attente)` avec `provider_transaction_id` unique et `checkout_url`.
  * Webhook signé HMAC SHA-256 (`X-MobileMoney-Signature`) en politique `fail closed` en production et en mode actif.
  * Réconciliation atomique et idempotente (`succeeded` -> `confirme`, `failed` -> `rejete`, `cancelled` -> `annule`, `refunded` -> `rembourse`) avec recalcul du solde commande et notification client.
* **Périmètre exclu** : stockage de données bancaires ou de codes PIN Mobile Money clients.

## 3. Règles métier explicites

* Le moyen Mobile Money doit être activé dans `shop_settings.accept_mobile_money`.
* Impossible d'initier un paiement sur une commande `annulee` ou `refusee`, ni pour un montant supérieur à `order.balance_due`.
* Un client ne peut initier un paiement que pour sa propre commande (ou avec le `guest_token` correspondant pour une commande invité).
* L'initiation et le webhook sont strictement idempotents via la clé unique `provider_transaction_id`.
* Un webhook dont la signature HMAC est invalide ou absente est rejeté (`403 Forbidden`).

## 4. Modèles de données et politique de conservation

* **Table SQLAlchemy** : `payments` enrichie avec `provider_name` (`String(50)`), `provider_transaction_id` (`String(128)`, unique et indexé), `checkout_url` (`String(500)`), `provider_error` (`Text`).
* **Migration Alembic** : `d7a3f5c82e14_payment_provider_fields.py`, vérifiée en `upgrade head`, `alembic check` et `downgrade base`.
* **Politique de conservation** : conservée avec l'historique comptable des commandes et paiements.

## 5. Permissions et sécurité

* `payments:read` : consultation de l'état de l'adaptateur (`GET /api/payments/mobile-money/status`).
* Initiation : client propriétaire (JWT), invité (`guest_token` vérifié en temps constant) ou personnel (`payments:record`).
* Webhook : authentifié par signature HMAC SHA-256 en temps constant (`hmac.compare_digest`), politique `fail closed` en production ou lorsque `MOBILE_MONEY_ENABLED=true`.

## 6. Contrat API et OpenAPI

* `GET /api/payments/mobile-money/status` : état opérationnel de l'adaptateur (fournisseur, devise, mode `live`/`simule`).
* `POST /api/payments/mobile-money/initiate` : initie une transaction Mobile Money et retourne le paiement créé avec `checkout_url` et `provider_transaction_id`.
* `POST /api/payments/mobile-money/webhook` : reçoit et réconcilie les callbacks opérateur/agrégateur.

## 7. Plan de tests et critères d'acceptation

* Initiation par client connecté, par invité (`guest_token`), rejet `403` sur accès croisé et idempotence sur `idempotency_key`.
* Signature HMAC valide, invalide (`403`) et fail closed en production sans secret.
* Réconciliation webhook (`succeeded`, `failed`, `refunded`), rejeu idempotent sans double comptabilisation, notification client et garde-fous métier (`400` sur commande annulée ou surpaiement).

