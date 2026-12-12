# Audit de préparation au déploiement et connexion aux services externes

**Date d'analyse :** 2026-12-03  
**Périmètre analysé :** Configuration (`backend/app/core/config.py`, `backend/.env.example`), conteneurisation (`backend/Dockerfile`, `deployment/docker-compose.prod.yml`, `deployment/reverse-proxy/Caddyfile`), initialisation (`backend/app/seed.py`) et adaptateurs externes (Mobile Money, Email SMTP/HTTP, SMS HTTP, WhatsApp Cloud API).

## 1. Verdict global

Le moteur métier backend est solide et validé par la suite de tests automatisés, mais **n'est pas prêt à être déployé tel quel avec des services externes réels** sans les garde-fous de configuration et l'intégration sandbox d'opérateurs concrets.

## 2. Ce qui est déjà prêt

* **Qualité logicielle et schéma relationnel** : 79 tests automatisés passent sans avertissement, Pyright rapporte 0 erreur, 14 migrations Alembic sont vérifiées en `upgrade head`, `check` et `downgrade base`, et le contrat OpenAPI (152 opérations sur 129 chemins) est typé et exporté.
* **Sécurité socle** :
  * validation stricte de `SECRET_KEY` (au moins 32 caractères et différente de la valeur par défaut) en production ;
  * désactivation de `/docs` en production ;
  * exécution du conteneur sous utilisateur non root (`appuser`) ;
  * vérification HMAC SHA-256 fail closed en production pour WhatsApp et Mobile Money ;
  * limitation de débit sur les routes sensibles, permissions granulaires (`require_permission`) sur tous les routeurs, et scripts de sauvegarde/restauration PostgreSQL + médias testables.
* **Socle d'exploitation Docker** : `deployment/docker-compose.prod.yml` orchestre PostgreSQL 16, le backend et Caddy HTTPS avec healthchecks, limites mémoire, aucun port backend exposé directement, et exécution automatique des migrations Alembic et du seed idempotent au démarrage.

## 3. Points bloquants identifiés avant mise en production

1. **Repli silencieux en mode simulé, y compris en production** :
   * Dans `provider_service.py`, si `MOBILE_MONEY_ENABLED` vaut `false` ou si `MOBILE_MONEY_API_URL` / `MOBILE_MONEY_API_KEY` manquent, `call_provider_initiate` renvoie un succès factice avec une URL `https://pay.simulated.local/...`. En production, un client verrait un paiement initié qui n'existe chez aucun opérateur.
   * Les canaux de notification (`email`, `sms`, `whatsapp`) exposent également un mode `simule` lorsque désactivés ou incomplètement configurés, au lieu de signaler clairement un canal désactivé ou de bloquer un canal activé incomplet en production.
2. **Adaptateurs externes génériques non liés à un opérateur réel** :
   * Les adaptateurs Mobile Money, SMS HTTP et Email HTTP utilisent un format JSON générique. Aucun fournisseur réel (Orange Money, MTN MoMo, Wave, CinetPay, FedaPay, Twilio, Brevo, Resend, etc.) n'utilise ce contrat sans adaptation dédiée (payload, en-têtes d'authentification, format de webhook et signature).
   * Les tests actuels couvrent des appels mockés et non des environnements sandbox réels.
3. **Identifiants et paramètres par défaut acceptés en production** :
   * Seule `SECRET_KEY` était vérifiée dans `Settings.validate_production_secrets`.
   * `DEFAULT_ADMIN_PASSWORD` (`ChangeMe123!`), `WHATSAPP_VERIFY_TOKEN` (`bakery-whatsapp-verify-token`), `CORS_ORIGINS` (`localhost`), `DEBUG=true` et les canaux externes activés avec des clés manquantes n'étaient pas bloqués au démarrage en production.
4. **Messages proactifs WhatsApp hors fenêtre de 24 h** :
   * L'envoi sortant WhatsApp n'utilise actuellement que des messages `type: "text"`. Meta refuse les messages texte libres au-delà de 24 h après le dernier message client ; des templates approuvés Meta sont nécessaires pour les notifications proactives (suivi commande, code PIN livraison).
5. **Absence de recette de paiement bout en bout en sandbox** :
   * Aucun cycle complet (initiation réelle, paiement sandbox, réception du webhook signé de l'opérateur, réconciliation et remboursement) n'a encore été exécuté contre un fournisseur réel.

## 4. Points importants mais non bloquants

* **Verrouillage des dépendances et parité Python** : `backend/pyproject.toml` définit des bornes minimales (`>=`) sans fichier `uv.lock`, et le `Dockerfile` utilise Python 3.12 tandis que l'environnement de test local utilise Python 3.14.
* **Documentation des variables d'environnement** : `backend/.env.example` ne recensait pas les variables Email, SMS, Mobile Money, politiques de rétention ni `DISABLED_MODULES`.
* **Mono-worker en mémoire** : `--workers 1` est cohérent avec le rate limiter et les WebSockets en mémoire, mais nécessitera Redis en cas de montée en charge horizontale multi-instances.
* **Observabilité et edge** : absence de suivi d'erreurs externe (ex. Sentry), de métriques applicatives et de journalisation d'accès / rate limiting edge dans `Caddyfile`.
* **Appels HTTP sortants synchrones** : `urllib.request` bloque la boucle de requête (timeout 10 à 12 s) lors de l'initiation Mobile Money.
* **Intégration continue et tests de charge** : absence de pipeline CI automatisé et de campagne de montée en charge.

## 5. Plan de résolution par étapes

### Étape 1 : Garde-fous de configuration en production (résolue et testée)
* `Settings.validate_production_secrets` durci dans `backend/app/core/config.py` lorsque `ENVIRONMENT=production` :
  * [x] interdit `DEBUG=true` ;
  * [x] interdit `DEFAULT_ADMIN_PASSWORD` par défaut (`ChangeMe123!`) ou inférieur à 12 caractères ;
  * [x] interdit `CORS_ORIGINS` vide, contenant `*` ou pointant vers `localhost` / `127.0.0.1` / `0.0.0.0` ;
  * [x] exige tous les secrets/URLs requis dès qu'un service externe est activé :
    * `WHATSAPP_ENABLED=true` : `WHATSAPP_APP_SECRET`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, et `WHATSAPP_VERIFY_TOKEN` différent de la valeur par défaut ;
    * `EMAIL_ENABLED=true` : `SMTP_HOST` (si `EMAIL_PROVIDER=smtp`) ou `EMAIL_API_URL` + `EMAIL_API_KEY` (si `EMAIL_PROVIDER=http_api`), et `EMAIL_FROM` hors domaine `.local` ;
    * `SMS_ENABLED=true` : `SMS_API_URL` et `SMS_API_KEY` ;
    * `MOBILE_MONEY_ENABLED=true` : `MOBILE_MONEY_API_URL`, `MOBILE_MONEY_API_KEY` et `MOBILE_MONEY_WEBHOOK_SECRET`.
* Suppression du repli silencieux en mode simulé lorsque `ENVIRONMENT=production` :
  * [x] `POST /api/payments/mobile-money/initiate` retourne `503 Service Unavailable` si Mobile Money n'est pas activé et configuré en production (jamais d'URL `pay.simulated.local`).
  * [x] `GET /api/payments/mobile-money/status` et `GET /api/notifications/channels-status` affichent `desactive` (et jamais `simule`) en production lorsqu'un canal est coupé.
  * [x] `notification_service.py` enregistre le statut `echec` avec détail explicite en production si un canal externe est appelé alors qu'il est désactivé ou non configuré.
* [x] `backend/.env.example` complété avec toutes les variables du moteur et couvert par `backend/tests/test_production_config_guardrails.py`.

### Étape 2 : Adaptateurs réels par fournisseur et validation sandbox
* Sélectionner les opérateurs/agrégateurs cibles (Mobile Money, SMS, Email).
* Implémenter les pilotes spécifiques par fournisseur (contrat JSON, authentification, format de webhook et vérification de signature).
* Exécuter une recette bout en bout en environnement sandbox (initiation, webhook signé, rapprochement, échec, remboursement).

### Étape 3 : Templates WhatsApp, verrouillage des dépendances et client httpx (résolue et testée)
* [x] Support des templates approuvés Meta (`type: "template"`, `WHATSAPP_DEFAULT_LANGUAGE`, `WHATSAPP_TEMPLATE_ORDER_UPDATE`) dans `whatsapp_service.py` avec détection de fenêtre 24 h (`has_recent_whatsapp_session`), bascule automatique sur erreur Meta `131047` et exposition `template_configured` dans `GET /api/notifications/channels-status`.
* [x] Lockfile `backend/uv.lock` généré et branché en mode gelé dans `backend/Dockerfile` (`uv sync --frozen --no-dev`) et `.github/workflows/backend-ci.yml` (`uv sync --frozen --extra dev`).
* [x] Migration de tous les appels HTTP sortants (WhatsApp, Email HTTP, SMS HTTP, Mobile Money) vers un client unifié `httpx` (`backend/app/core/http_client.py`) avec timeouts maîtrisés et reprises bornées sur erreurs transitoires (`429`, `5xx`, transport). Validé par `backend/tests/test_whatsapp_templates_and_http_client.py`.

### Étape 4 : Observabilité, durcissement edge et recette préproduction (résolue et testée)
* [x] `deployment/reverse-proxy/Caddyfile` complété : logs d'accès JSON avec rotation (`roll_size 20mb`, `roll_keep 10`), suppression de l'en-tête `Server`, limite de corps `10MB` sur `/api/*`, service statique direct `/media/*` avec cache immuable et fallback SPA frontend `/srv/frontend` (volumes ajoutés dans `deployment/docker-compose.prod.yml`).
* [x] Suivi d'erreurs externe optionnel (`SENTRY_DSN`, `send_default_pii=False`) et métriques opérationnelles (`GET /api/system/metrics`, admin uniquement : trafic, taux 5xx, latence moyenne, disque média, connexions WebSocket actives, dernière rétention) dans `backend/app/core/observability.py`.
* [x] Pipeline CI GitHub Actions (`.github/workflows/backend-ci.yml`) exécutant Pyright, Alembic (`upgrade head`, `check`, `downgrade base`), l'export OpenAPI et `pytest -v`.
* [x] Script non destructif de recette préproduction (`deployment/scripts/preprod_smoke_check.sh`) et tests dédiés (`backend/tests/test_observability_and_ci_infra.py`).
* Reste à exécuter en environnement cible : déploiement effectif sur le serveur de préproduction avec exécution de `preprod_smoke_check.sh` et `verify_backup_restore.sh`.
