# Rapport d'audit technique et métier du Backend (6 axes et 5 points métier)

**Périmètre audité :** Moteur backend modulaire (`backend/app/modules/`, `backend/app/core/`, `backend/migrations/`, `deployment/`, `analytics/run_analytics.py`)  
**Base de référence :** Commit `ef739da` (14 modules autonomes, 133 opérations REST, 1 WebSocket, 37 tables, 9 migrations Alembic, 58 tests passants, 0 erreur Pyright).

## 1. Axe API (Schémas, erreurs, pagination, filtres et cohérence)

### Points solides
* Contrat OpenAPI généré et exporté (`documentation/openapi.json`) avec 133 opérations sur 113 chemins et tags organisés par module.
* Codes HTTP cohérents (`400`, `401`, `403`, `404`, `409`, `422`, `429`) et gestionnaire global 500 avec `request_id`.
* Validation Pydantic systématique en entrée (téléphones normalisés, URL d'images sécurisées, plages numériques).

### Constats et écarts identifiés
* **API-01 (Élevé) : 35 endpoints JSON sans `response_model` typé** : les endpoints analytiques (`/api/analytics/*`), comportementaux (`/api/tracking/analytics/*`), de découverte (`/api/modules`, `/api/modules/manifest`), de suivi GPS (`/api/deliveries/order/{order_id}/tracking`), de besoins production (`/api/recipes/production-needs`) et d'actions assistant retournent des dictionnaires libres. Dans `openapi.json`, leurs schémas de réponse apparaissent sans structure typée, ce qui freine la génération automatique de clients TypeScript côté frontend.
* **API-02 (Moyen) : Pagination absente sur 8 listes susceptibles de croître** : `GET /api/users`, `GET /api/categories`, `GET /api/deliveries/couriers`, `GET /api/deliveries/courier/mine`, `GET /api/engagement/favorites`, `GET /api/media/gallery`, `GET /api/assistant/staff/actions` et `GET /api/inventory/alerts` n'acceptent pas `skip` et `limit`.
* **API-03 (Faible) : Absence de métadonnées de pagination (`total`, `has_more`)** : les collections renvoient des tableaux bruts `list[T]` sans compteur global, compliquant la pagination côté back-office.

## 2. Axe Base de données (Relations, contraintes, index, intégrité et migrations)

### Points solides
* 37 tables SQLAlchemy 2.0 avec contraintes `CHECK` sur les montants, quantités, plages de dates et pourcentages.
* Synchronisation parfaite vérifiée par `alembic check` (`No new upgrade operations detected`) ainsi que par un cycle complet `upgrade head` puis `downgrade base` sur les 9 migrations.
* Verrouillage pessimiste `with_for_update()` sur les mutations concurrentes critiques (commandes, paiements, stocks, promotions).

### Constats et écarts identifiés
* **DB-01 (Moyen) : 9 clés étrangères non indexées** : `orders.promotion_id` (fortement sollicité dans les statistiques promotions), `orders.created_by_user_id`, `notifications.order_id`, `expenses.recorded_by_user_id`, `payments.recorded_by_user_id`, `purchases.expense_id`, `purchases.recorded_by_user_id`, `referrals.triggered_order_id` et `stock_movements.user_id`. Sous PostgreSQL, l'absence d'index sur clé étrangère ralentit les jointures et les suppressions/mises à jour parentales.
* **DB-02 (Moyen) : Chargement `lazy="selectin"` généralisé sur `Order`** : pertinent pour les endpoints unitaires, mais pénalisant lorsque `ml_service.py` ou les exports chargent un grand volume de commandes complètes (avec `items`, `payments`, `delivery`, `customer`) en mémoire Python.

## 3. Axe Sécurité (Permissions réelles, accès croisés, protection des données et rate limiting)

### Points solides
* Hachage `bcrypt`, jetons JWT typés (`access`, `refresh`, `password_reset`) liés à `token_version` avec révocation globale (`logout-all`), rotation et réinitialisation à usage unique.
* Contrôles anti force brute (login, PIN livraison, assistant public, tracking, commande invité), HMAC SHA-256 fail closed sur WhatsApp, anti auto verrouillage admin, validation anti XSS sur URL d'images, conteneur non root (`appuser`), en-têtes HTTP de sécurité.
* Isolation client vérifiée (`customer_id == current_customer.id`), PIN livraison masqué aux livreurs (`CourierDeliveryOut`), revérification RBAC anti TOCTOU sur les confirmations d'actions assistant.

### Constats et écarts identifiés
* **SEC-01 (Élevé) : Bascule incomplète de `require_roles` vers `require_permission`** : sur 78 gardes d'accès dans les routeurs, 26 utilisent `require_permission(...)` et 52 utilisent encore directement `require_roles(...)` (`analytics_ml`, `catalog/catalog_router`, `core_auth/settings_router`, `customers`, `deliveries`, `procurement_finance`, `production_inventory`). Achever la migration sur 100 % des routes rendra le registre décentralisé `/api/users/permissions` pleinement autoritatif.
* **SEC-02 (Moyen) : Absence de rate limiting sur `GET /api/deliveries/order/{order_id}/tracking?guest_token=...`** : l'endpoint `/api/orders/guest/{reference}` limite les tentatives de `token`, mais pas le endpoint de suivi GPS invité.
* **SEC-03 (Moyen) : Droit à l'effacement / anonymisation RGPD sur les données comportementales** : la purge par ancienneté (180 jours) existe, mais aucun endpoint ne permet d'anonymiser à la demande l'historique `user_behavior_events` d'un client.
* **SEC-04 (Faible) : Rate limiter uniquement en mémoire locale** : adapté au mode mono-worker actuel (`--workers 1`), mais à doubler d'une limitation au niveau du reverse proxy Caddy et à externaliser (Redis) si le déploiement passe un jour en multi-instances.

## 4. Axe Métier (Commandes, paiements, annulations, stocks, marges et livraisons)

### Points solides
* Machine à états stricte de 10 statuts, historisation des prix/options/coûts (`unit_cost_snapshot`), CUMP recalculé atomiquement à chaque achat fournisseur, remboursement automatique du crédit portefeuille interne lors d'une annulation ou d'un refus, garde-fou anti surpaiement et blocage des paiements sur commande annulée.

### Constats et écarts identifiés
* **MET-01 (Élevé) : Effets de bord incomplets lors d'une annulation ou d'un refus de commande** :
  * Les paiements déjà `CONFIRMED` sur une commande annulée restent confirmés sans workflow de remboursement (`REFUNDED`) ni alerte d'écart de caisse.
  * Si la commande annulée avait utilisé une promotion (`promotion_id`), `promo.current_uses` n'est pas décrémenté (un coupon à usage unique comme une récompense de parrainage est définitivement perdu).
  * Si la commande passe de `en_preparation` à `annulee` après un déstockage `auto_deduct_stock=True`, aucune réintégration ni bascule en perte (`WASTE`) n'est proposée.
* **MET-02 (Moyen) : Démarrage d'une livraison non conditionné à l'état de la commande** : `POST /api/deliveries/{delivery_id}/start` autorise le passage en `en_cours` même si la commande associée est encore `nouvelle` (non confirmée et non préparée) ou déjà `annulee`/`refusee`.
* **MET-03 (Moyen) : Biais de marge sur les produits sans recette** : si un produit n'a pas de recette enregistrée, `unit_cost_snapshot` vaut `0.00`, ce qui gonfle artificiellement les marges brutes affichées dans le tableau de bord et les exports sans afficher d'indicateur de complétude des recettes.

## 5. Axe Data Science (Qualité des données, précision, biais et performances)

### Points solides
* Approche statistique légère sans dépendance lourde, porte `GET /api/analytics/data-readiness` vérifiant la collecte minimale avant tout modèle ML avancé, saisonnalité hebdomadaire dès 14 jours, backtesting glissant (`MAE`, `MAPE`), prise en compte du taux de perte (`WASTE`) et démarrage à froid sur les recommandations.

### Constats et écarts identifiés
* **DS-01 (Élevé) : Absence de garde-fou de fiabilité et d'intervalle d'incertitude dans les sorties de prévision** : `forecast_product_sales` et `forecast_ingredient_needs` renvoient des quantités exploitables même avec 2 jours d'historique ou un `MAPE` élevé, sans niveau de confiance (`faible`, `moyenne`, `elevee`), sans intervalle bas/haut (`predicted_min`, `predicted_max`), ni comparaison à une baseline naïve.
* **DS-02 (Moyen) : Biais des jours de fermeture et des pics promotionnels** : les jours sans vente (y compris jours de fermeture hebdomadaire de l'atelier) sont traités comme une demande nulle, tirant la moyenne et la tendance vers le bas ; à l'inverse, les commandes liées à une forte promotion ne sont pas distinguées de la demande organique.
* **DS-03 (Moyen) : Scalabilité des calculs ML en mémoire** : `compute_rfm_segments`, `recommend_complementary_products`, `recommend_for_customer` et `evaluate_promotions_performance` chargent l'intégralité de l'historique `Order` en Python sans fenêtre temporelle ni agrégation SQL préalable.

## 6. Axe Exploitation (Déploiement, sauvegardes restaurables, logs, monitoring et erreurs)

### Points solides
* Conteneur backend non root (`appuser`), `docker-compose.prod.yml` avec migrations + seeding idempotent et limites mémoire, `Caddyfile` HTTPS automatique, logs JSON structurés avec `X-Request-ID`, scripts `backup_postgres.sh` (rotation 14 jours + `rclone`) et `restore_postgres.sh`, politique de rétention intégrée à `analytics/run_analytics.py`.

### Constats et écarts identifiés
* **OPS-01 (Critique) : Restauration PostgreSQL cassante sur base non vide et absence de sauvegarde des médias** : `backup_postgres.sh` n'utilise pas `--clean --if-exists` dans `pg_dump` et `restore_postgres.sh` exécute `psql -v ON_ERROR_STOP=1` directement dans la base existante, ce qui échoue dès la première table existante. De plus, le volume `/app/media` (photos produits et preuves livraison) n'est pas sauvegardé par le script.
* **OPS-02 (Moyen) : Absence de healthcheck Docker backend et de supervision opérationnelle** : le service `backend` dans `docker-compose.prod.yml` n'a pas de `healthcheck`, il n'existe pas d'endpoint de métriques opérationnelles (latence, erreurs 5xx, espace disque média, état du dernier batch cron/rétention) ni d'alerte sur échec des tâches planifiées.
* **OPS-03 (Faible) : `Caddyfile` incomplet pour la production complète** : pas de journalisation structurée côté proxy, pas de limite de taille de requête/rate limit edge et pas encore de bloc de service du frontend/PWA.

## 7. Examen détaillé des 5 points métier spécifiques

### Point 1 : Production (planning de fabrication, affectation et avancement)
* **État actuel** : `GET /api/recipes/production-needs` agrège uniquement les quantités totales d'ingrédients nécessaires pour les commandes en cours, et le suivi se limite au statut global de la commande (`en_attente_production`, `en_preparation`, `prete`).
* **Manques métier** : aucun planning journalier ou par créneau de fournée, aucune entité `ProductionBatch` / `ProductionTask`, aucune affectation de tâche à un membre de l'équipe production, aucun suivi d'avancement par étape (préparation, cuisson, garnissage, décoration, emballage) ni gestion de la capacité maximale de production par créneau.
* **Recommandation** : définir la fiche de besoin métier (selon `TEMPLATE_BESOIN_METIER.md`) pour enrichir le module `production_inventory` (ou créer un module dédié `production_planning`) avec lots de fabrication, affectation personnel, capacités journalières et suivi d'avancement par ligne de commande.

### Point 2 : Paiements (intégration directe Mobile Money)
* **État actuel** : `POST /api/payments` et `PATCH /api/payments/{payment_id}` assurent uniquement un **enregistrement manuel déclaratif** (montant, méthode `mobile_money`, référence externe libre).
* **Manques métier** : aucune intégration API directe avec un opérateur ou agrégateur Mobile Money (ex. FedaPay, Kkiapay, MTN MoMo, Moov Money, Wave, Orange Money) : pas d'initiation de paiement côté client, pas de webhook signé vérifié automatiquement, pas de clé d'idempotence `provider_transaction_id` unique, pas de réconciliation automatique ni de statut `rembourse`.
* **Recommandation** : introduire une abstraction `PaymentProvider` (adaptateurs interchangeables par agrégateur) avec endpoints d'initiation, webhook signé idempotent et statut `rembourse`, tout en conservant la saisie manuelle en secours.

### Point 3 : WhatsApp (gestion des conversations, erreurs de livraison et reprise)
* **État actuel** : `whatsapp_service.py` traite les messages texte entrants, route vers l'assistant client (`AssistantSession` expirant au bout de 2 h) et lance l'envoi sortant dans `BackgroundTasks`.
* **Manques métier critiques** :
  * **Statut d'envoi jamais mis à jour** : en mode `BackgroundTasks`, la notification est enregistrée à `status="en_cours"`, puis `dispatch_whatsapp_http` retourne un booléen ignoré ; en cas d'échec réseau ou d'erreur API Meta, la notification reste bloquée à `en_cours` sans journalisation d'erreur ni nouvelle tentative (retry/backoff).
  * **Webhooks de statut Meta ignorés** : le bloc `value.statuses` (`sent`, `delivered`, `read`, `failed` + code d'erreur Meta) n'est pas traité.
  * **Pas d'idempotence webhook** : l'identifiant unique `msg["id"]` (`wamid`) envoyé par Meta n'est pas stocké ; en cas de relivraison Meta, le message est traité deux fois (risque de double commande).
  * **Médias et reprise hors fenêtre 24 h non gérés** : les messages non textuels (audio, image, bouton interactif) sont silencieusement ignorés sans réponse polie, et la contrainte Meta de la fenêtre de conversation de 24 h (templates approuvés pour relancer un client) n'est pas gérée.
* **Recommandation** : stocker `external_message_id` (`wamid`, contrainte d'unicité), persister le statut final (`envoye`/`echec`/`livre`/`lu`) et le motif d'erreur dans une tâche dédiée avec retry borné, traiter `value.statuses`, répondre poliment aux formats non supportés et préparer le support des templates Meta.

### Point 4 : Notifications (fournisseurs d'envoi et configuration opérationnelle)
* **État actuel** : `POST /api/notifications` se contente d'écrire une ligne dans la table `notifications` (canaux `in_app`, `email`, `whatsapp`, `sms`). Aucun fournisseur SMTP/Email ni passerelle SMS n'est configuré ni appelé, et les transitions métier (commande confirmée, prête, livrée, code PIN, réinitialisation mot de passe) ne déclenchent pas d'envoi automatique.
* **Manques métier** : pas de configuration fournisseurs (`SMTP_*` / API Email, `SMS_PROVIDER_*`), pas de service dispatcher unifié par canal avec gestion des échecs et file de reprise, pas de préférences opt-in/opt-out client.
* **Recommandation** : créer un `NotificationDispatcher` léger dans `customers` avec adaptateurs configurables (`in_app`, `email` SMTP/API, `sms`, `whatsapp`), journalisation réelle du statut d'envoi (`en_attente`, `envoye`, `echec`, `error_detail`) et branchement sur les événements métier clés (notamment envoi du code PIN de livraison et du jeton de réinitialisation mot de passe).

### Point 5 : Prévisions (mesure de fiabilité avant recommandation opérationnelle)
* **État actuel** : `MAE` et `MAPE` sont calculés en backtesting glissant et `GET /api/analytics/data-readiness` contrôle la maturité globale pour le ML avancé, mais les prévisions retournées ne filtrent ni ne qualifient leur fiabilité opérationnelle.
* **Manques métier** : pas de qualification explicite (`reliability_tier`: `insuffisant` / `faible` / `moyenne` / `elevee`), pas de comparaison à une baseline naïve (`skill_score`), pas d'intervalle de prévision bas/haut, pas d'évaluation a posteriori comparant les prévisions persistées dans `sales_forecasts` aux ventes réellement constatées une fois l'horizon passé.
* **Recommandation** : ajouter un score de fiabilité explicite et un avertissement sur chaque prévision tant que l'historique est inférieur à 28 jours ou que l'erreur dépasse la baseline naïve, et ajouter un job de mesure d'erreur réelle (prévu vs réalisé) pour prouver la précision sur les données réelles de l'atelier avant de transformer les prévisions en recommandations automatiques d'achat ou de production.

## 8. Plan de remédiation priorisé

### Priorité P0 (immédiate avant mise en production)
1. [x] Corriger `backup_postgres.sh` (`--clean --if-exists`) et `restore_postgres.sh` + ajouter la sauvegarde du dossier `/app/media` et un test de restauration `verify_backup_restore.sh` (`OPS-01`). Validé par `test_backup_restore_scripts_integrity_and_media_support`.
2. [x] Sécuriser WhatsApp : déduplication `wamid`, mise à jour réelle du statut d'envoi (`envoye`/`echec`) + gestion de `value.statuses` et réponse de repli sur messages non texte (Point 3, migration Alembic `8b7c4d2e1a90`). Validé par `test_whatsapp_wamid_dedup_statuses_and_unsupported_media`.
3. [x] Corriger les annulations de commande : décrémenter `promo.current_uses`, passer les paiements confirmés en `rembourse` (`REFUNDED`), réintégration optionnelle du stock (`restock_on_cancel`), et empêcher le démarrage de livraison sur commande non prête ou annulée (`MET-01`, `MET-02`). Validé par `test_order_cancellation_refunds_payments_promo_quota_and_restocks` et `test_delivery_start_blocked_until_order_is_ready`.

### Priorité P1 (court terme, avant construction frontend)
4. [x] Typer les endpoints JSON clés sans `response_model` pour un `openapi.json` exploitable par le frontend (`API-01`), ajouter la pagination manquante sur les 8 collections (`API-02`) et créer les 9 index de clés étrangères (`DB-01`, migration Alembic `9c4e1a7b3d20`). Validé par `test_all_foreign_keys_are_indexed` et `test_openapi_json_endpoints_typed_and_collections_paginated`.
5. [x] Finaliser la bascule des 52 routes restantes vers `require_permission(...)` (`SEC-01`, 0 `require_roles` restant dans les routeurs) et ajouter le rate limiting sur le suivi invité (`SEC-02`). Validé par `test_zero_require_roles_remaining_and_guest_tracking_rate_limited`.
6. [x] Qualifier la fiabilité des prévisions (`reliability_tier`, `reliability_warning`, bornes `predicted_units_min`/`max`, comparaison `baseline_mae` et `beats_naive_baseline`) (`DS-01`, Point 5). Validé par `test_forecasts_expose_reliability_tier_bounds_and_baseline`.

### Priorité P2 (moyen terme, extensions métier avec fiche de besoin préalable)
7. Brancher un dispatcher réel de notifications (`email` SMTP/API + `sms` + `whatsapp`) avec suivi d'état et reprise (Point 4).
8. Intégrer un adaptateur Mobile Money opérateur/agrégateur avec webhook signé et idempotence (Point 2).
9. Concevoir le module/extension Planning de production (fournées, tâches, affectations, capacités) (Point 1).
10. Ajouter le `healthcheck` Docker backend, des métriques opérationnelles légères (`OPS-02`) et l'anonymisation RGPD comportementale (`SEC-03`).

