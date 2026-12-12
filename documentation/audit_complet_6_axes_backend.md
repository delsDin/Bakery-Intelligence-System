# Rapport d'audit complet du moteur Backend (6 axes et 5 points métier)

**Date de révision :** Audit réexécuté après intégration des chantiers P0, P1 et nettoyage complet du nommage Python.  
**Base de référence :** Commit `e05f954` (14 modules autonomes, 44 permissions granulaires, 133 opérations REST sur 113 chemins, 1 WebSocket, 37 tables, 11 migrations Alembic, 66 tests automatisés, 0 avertissement, 0 erreur Pyright).

## 1. Axe API (Schémas, erreurs, pagination, filtres et cohérence)

### État vérifié
* **100 % des endpoints JSON disposent désormais d'un `response_model` Pydantic typé** (0 dictionnaire JSON libre dans OpenAPI ; les 3 seuls endpoints sans schéma JSON sont les exports binaires CSV/XLSX).
* **Pagination généralisée** : les 8 collections précédemment non paginées (`users`, `categories`, `couriers`, `courier/mine`, `favorites`, `gallery`, `assistant/staff/actions`, `inventory/alerts`) acceptent désormais `skip` et `limit`.
* Codes HTTP uniformes (`200`, `201`, `204`, `400`, `401`, `403`, `404`, `409`, `422`, `429`) et gestionnaire global 500 avec `request_id`.

### Écarts restants identifiés
* **API-R1 (Moyen, nouveau constat) : 4 tags OpenAPI désalignés entre routeurs et manifestes** :
  * `Assistants intelligents` (routeur) vs `Assistants Intelligents` (manifeste)
  * `Fidélité, Favoris et Avis` (routeur) vs `Engagement et Fidélité` (manifeste)
  * `Paramètres de l'atelier` (routeur) vs `Paramètres Atelier` (manifeste)
  * `Tableau de bord et Statistiques` (routeur) vs `Tableau de Bord et Analytique` (manifeste)
  * Conséquence : ces 4 groupes apparaissent sans description dans la documentation OpenAPI générée.
* **API-R2 (Faible) : Types de contenu binaires non déclarés dans OpenAPI pour les 3 exports CSV/XLSX** (`/api/analytics/exports/orders`, `/profitability`, `/expenses` apparaissent encore sous `application/json` vide dans `openapi.json` au lieu de `text/csv` et `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`).
* **API-R3 (Faible) : Absence d'enveloppe de pagination (`total`, `has_more`)** sur les listes paginées qui renvoient un tableau JSON brut.

## 2. Axe Base de données (Relations, contraintes, index, intégrité et migrations)

### État vérifié
* **37 tables SQLAlchemy 2.0** et **0 clé étrangère non indexée** (les 9 index manquants ont été ajoutés par la migration `9c4e1a7b3d20`).
* **11 migrations Alembic** vérifiées en `upgrade head`, `alembic check` (`No new upgrade operations detected`) et `downgrade base` sans erreur.
* Contraintes `CHECK` sur tous les montants, quantités, pourcentages et dates, et verrous transactionnels `with_for_update()` sur les ressources critiques.

### Écarts restants identifiés
* **DB-R1 (Moyen) : Chargement `lazy="selectin"` systématique sur `Order`** : adapté aux lectures courantes, mais à contourner par des requêtes SQL agrégées ou `noload` lorsque le volume historique dépassera plusieurs milliers de commandes dans `ml_service.py` et les exports.

## 3. Axe Sécurité (Permissions réelles, accès croisés, protection des données et rate limiting)

### État vérifié
* **0 `require_roles(...)` restant dans les routeurs** : 78 gardes `require_permission(...)` actifs couvrant les 44 permissions granulaires déclarées par les 14 modules.
* Rate limiting complet sur login, réinitialisation mot de passe, confirmation PIN livraison, assistant public, collecte comportementale, commande invité, consultation commande invité et suivi livraison invité (`?guest_token=`).
* Authentification JWT typée avec `token_version`, révocation globale (`logout-all`), HMAC WhatsApp fail closed, anti auto verrouillage admin, validation anti XSS des URLs d'images, conteneur non root (`appuser`), en-têtes de sécurité HTTP.

### Écarts restants identifiés
* **SEC-R1 (Moyen, nouveau constat) : Permission `assistants_whatsapp:staff:use` déclarée mais non branchée sur `assistant_router.py`** : les 4 routes `/api/assistant/staff*` utilisent encore `get_current_staff` au lieu de `require_permission(ASSISTANT_STAFF_USE)`. Un utilisateur possédant uniquement le rôle `livreur` peut donc atteindre le endpoint (même si les intents internes filtrent ensuite par rôle), en décalage avec le catalogue `/api/users/permissions`.
* **SEC-R2 (Moyen) : Absence d'endpoint d'anonymisation RGPD à la demande sur `user_behavior_events`** : la purge automatique à 180 jours est active, mais un client ne peut pas encore demander l'effacement immédiat de son historique comportemental.
* **SEC-R3 (Faible) : Rate limiter en mémoire locale** : cohérent avec le déploiement mono-worker (`--workers 1`), à compléter par une limitation edge côté Caddy ou un stockage partagé (Redis) en cas de passage multi-instances.

## 4. Axe Métier (Commandes, paiements, annulations, stocks, marges et livraisons)

### État vérifié
* **Annulations et refus cohérents** : restitution automatique du crédit portefeuille interne, restitution du quota `promo.current_uses`, passage automatique des paiements confirmés en `rembourse` (`REFUNDED`) et des paiements en attente en `annule`, remise à zéro de `paid_amount` et `balance_due`, journalisation dans `audit_logs`, et réintégration optionnelle du stock (`restock_on_cancel=True`).
* **Livraison synchronisée avec la production** : `POST /api/deliveries/{delivery_id}/start` bloque tout démarrage (`400`) tant que la commande n'est pas `prete` ou `en_livraison_ou_retrait`, et interdit le démarrage sur commande annulée ou refusée.
* Machine à états 10 statuts, CUMP automatique à l'achat, historisation prix et coûts (`unit_cost_snapshot`), code PIN masqué aux livreurs.

### Écarts restants identifiés
* **MET-R1 (Moyen) : Indicateur de complétude des recettes absent sur les KPI de marge** : un produit sans recette saisie possède `unit_cost_snapshot = 0.00`, ce qui peut surestimer la marge brute du tableau de bord sans avertir le gestionnaire du pourcentage de produits sans fiche recette.

## 5. Axe Data Science (Qualité des données, précision, biais et performances)

### État vérifié
* **Fiabilité des prévisions désormais qualifiée** : chaque prévision produit expose `reliability_tier` (`insuffisant`, `faible`, `moyenne`, `elevee`), `reliability_warning`, `predicted_units_min`, `predicted_units_max`, `baseline_mae` et `beats_naive_baseline` ; le niveau de fiabilité et l'avertissement sont propagés aux prévisions d'ingrédients.
* Porte `GET /api/analytics/data-readiness` contrôlant le volume et la profondeur des données avant tout entraînement ML avancé.
* Saisonnalité hebdomadaire (dès 14 jours), backtesting glissant (`MAE`, `MAPE`), taux de perte `WASTE` et démarrage à froid sur les recommandations.

### Écarts restants identifiés
* **DS-R1 (Moyen) : Biais des jours de fermeture atelier et des pics promotionnels** : les jours fermés sont encore comptabilisés comme zéro demande dans la série journalière, et les ventes sous forte promotion ne sont pas isolées de la demande organique.
* **DS-R2 (Moyen) : Évaluation a posteriori (prévu vs réalisé) non automatisée** : les prévisions persistées dans `sales_forecasts` ne sont pas encore comparées automatiquement aux ventes réelles constatées à l'échéance pour suivre la dérive réelle en production.
* **DS-R3 (Moyen) : Agrégation en mémoire Python sur l'historique complet** pour `compute_rfm_segments`, les recommandations et l'évaluation promotions (à borner par fenêtre temporelle ou agréger en SQL à mesure que le volume augmente).

## 6. Axe Exploitation (Déploiement, sauvegardes restaurables, logs, monitoring et erreurs)

### État vérifié
* **Sauvegardes restaurables et complètes** : `backup_postgres.sh` utilise `--clean --if-exists`, vérifie l'intégrité `gzip -t`, sauvegarde aussi `/app/media`, applique la rotation locale et synchronise `rclone` ; `restore_postgres.sh` supporte `--media` et `TARGET_DB` ; `verify_backup_restore.sh` permet un test automatique de restauration en base temporaire isolée.
* Conteneur non root (`appuser`), `docker-compose.prod.yml` avec migrations + seeding idempotent, logs JSON structurés avec `X-Request-ID`, politique de conservation intégrée au cron `analytics/run_analytics.py`.

### Écarts restants identifiés
* **OPS-R1 (Moyen) : Absence de `healthcheck` Docker sur le service `backend`** dans `deployment/docker-compose.prod.yml` et absence d'endpoint de métriques opérationnelles légères (taux d'erreur 5xx, espace disque `/app/media`, date du dernier batch cron/rétention, connexions WebSocket actives).
* **OPS-R2 (Faible) : `Caddyfile` à compléter lors du branchement frontend** (journalisation d'accès, limitation de débit edge et service des assets statiques/PWA).

## 7. Bilan actualisé des 5 points métier spécifiques

### Point 1 : Production (planning de fabrication, affectation et avancement)
* **Statut : Résolu et testé**. Le planning de fabrication atelier (`planning_models.py`, `planning_service.py`, `planning_router.py`, migration `f3b9c2d41a87`, fiche `documentation/modules/production_planning.md`) couvre désormais les capacités journalières (`max_units`, `max_batches`), les fournées par date et créneau, l'affectation validée aux opérateurs `production`/`admin`, le suivi étape par étape avec auto-démarrage et taux d'avancement, la clôture avec quantités produites et pertes, la génération idempotente depuis les commandes actives et la synthèse journalière de charge par opérateur. Validé par `tests/test_production_planning.py`.

### Point 2 : Paiements (intégration directe Mobile Money)
* **Statut : Résolu et testé**. L'adaptateur Mobile Money (`provider_service.py`, migration `d7a3f5c82e14`) supporte désormais l'initiation idempotente (`POST /api/payments/mobile-money/initiate` pour client connecté, invité ou staff), la consultation d'état (`GET /api/payments/mobile-money/status`) et la réconciliation atomique par webhook signé HMAC SHA-256 (`POST /api/payments/mobile-money/webhook`, fail closed) avec recalcul du solde et notification client. Validé par `tests/test_mobile_money_provider.py`.

### Point 3 : WhatsApp (gestion des conversations, erreurs de livraison et reprise)
* **Statut : Largement fiabilisé en P0, reste l'évolution templates 24 h**. La déduplication idempotente par `wamid`, le traitement des accusés de livraison Meta (`value.statuses`), la mise à jour asynchrone des statuts d'envoi avec reprise bornée et la réponse polie aux médias non textuels sont désormais opérationnels et testés. Il restera à ajouter la gestion des templates approuvés Meta pour relancer un client au-delà de la fenêtre de session de 24 h.

### Point 4 : Notifications (fournisseurs d'envoi et configuration opérationnelle)
* **Statut : Résolu et testé**. Un dispatcher réel multi-canaux (`notification_service.py`) gère `in_app`, `email` (SMTP TLS/SSL et API HTTP JSON), `sms` (passerelle HTTP JSON) et `whatsapp` (Meta Cloud API) en tâche de fond avec suivi `external_message_id` / `error_detail`, endpoints `GET /api/notifications`, `GET /api/notifications/channels-status` et `POST /api/notifications/{id}/retry`, et branchement automatique sur création commande (avec PIN), statuts commande, livraisons et réinitialisation mot de passe. Validé par `tests/test_notification_dispatcher.py`.

### Point 5 : Prévisions (mesure de fiabilité, calendrier et suivi prévu vs réalisé)
* **Statut : Résolu et testé**. Les prévisions exposent le palier de fiabilité, les bornes d'incertitude, la baseline naïve, l'exclusion des jours de fermeture (`closed_weekdays`, `closed_dates` dans `ShopSettings`) et l'isolation des pics promotionnels (`exclude_promo_spikes`). Le suivi a posteriori prévu vs réalisé (`POST /api/analytics/forecasts/evaluate`, `GET /api/analytics/forecasts/accuracy`, migration `a1f8e3b92c64`, fiche `documentation/modules/forecast_evaluation_and_calendar.md`) et son intégration dans `analytics/run_analytics.py` mesurent automatiquement la MAE, la MAPE et le biais réel. Validé par `tests/test_forecast_evaluation_and_calendar.py`.

## 8. Synthèse des actions recommandées restantes

### Correctifs rapides (résolus et validés)
1. [x] Aligner les 4 noms de tags OpenAPI entre `manifest.py` et routeurs (`API-R1`) et typer le média binaire des 3 exports CSV/XLSX dans OpenAPI (`API-R2`).
2. [x] Brancher `require_permission(ASSISTANT_STAFF_USE)` sur les 4 routes `/api/assistant/staff*` (`SEC-R1`).
3. [x] Ajouter le `healthcheck` Docker sur `backend` dans `docker-compose.prod.yml` (`OPS-R1`) et l'endpoint d'anonymisation RGPD comportementale `DELETE /api/tracking/me` (`SEC-R2`). Validé par `test_openapi_tags_aligned_binary_exports_assistant_perm_rgpd_and_healthcheck`.

### Extensions métier structurantes (chacune précédée de sa fiche `TEMPLATE_BESOIN_METIER.md`)
4. [x] Dispatcher réel de notifications multi-canaux (Email SMTP/API, SMS, WhatsApp) branché sur les événements métier clés (Point 4, fiche `documentation/modules/notifications_dispatcher.md`).
5. [x] Adaptateur de paiement Mobile Money opérateur/agrégateur avec webhook signé et idempotence (Point 2, fiche `documentation/modules/mobile_money_provider.md`).
6. [x] Planning de fabrication atelier : fournées, affectation tâches, suivi d'avancement et capacité journalière (Point 1, fiche `documentation/modules/production_planning.md`).
7. [x] Mesure prévue vs réalisée sur `sales_forecasts` et prise en compte des jours de fermeture / promotions dans les prévisions (`DS-R1`, `DS-R2`, fiche `documentation/modules/forecast_evaluation_and_calendar.md`).
