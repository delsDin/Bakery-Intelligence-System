# Fiche de besoin métier : Suivi prévu vs réalisé et calendrier des prévisions

Extension fonctionnelle des modules `analytics_ml` et `core_auth` répondant aux écarts `DS-R1` et `DS-R2` de l'audit (`documentation/audit_complet_6_axes_backend.md`).

## 1. Identité et activation du module

* **Nom technique** : `analytics_ml` (extension du moteur de prévision) et `core_auth` (calendrier de fermeture dans `ShopSettings`)
* **Nom fonctionnel** : Évaluation a posteriori des prévisions (`sales_forecasts`) et correction des biais de fermeture et de promotion
* **Caractère** : Extension de `analytics_ml` (`required=False`) et `core_auth` (`required=True`)
* **Dépendances déclarées** : `orders`, `catalog`, `core_auth`

## 2. Besoins métier et objectifs

* **Problème résolu pour l'atelier** :
  * Empêcher que les jours de fermeture hebdomadaires ou exceptionnels de l'atelier ne soient interprétés comme une demande nulle dans l'historique ou ne génèrent des prévisions sur des jours fermés (`DS-R1`).
  * Éviter qu'une opération promotionnelle ponctuelle ne gonfle artificiellement les prévisions organiques des semaines suivantes (`DS-R1`).
  * Mesurer objectivement la dérive réelle du modèle en production en comparant les prévisions persistées dans `sales_forecasts` aux ventes réellement constatées une fois l'échéance passée (`DS-R2`).
* **Acteurs concernés** : Personnel (`admin`, `production`, `commercial`, `stocks_finances`) et tâche batch cron (`analytics/run_analytics.py`).
* **Périmètre inclus** :
  * Configuration des jours hebdomadaires fermés (`closed_weekdays`) et dates exceptionnelles fermées (`closed_dates`) dans `ShopSettings`.
  * Filtrage des jours fermés dans l'historique, le backtesting et l'horizon futur des prévisions de ventes.
  * Ajustement de la demande organique en isolant les pics liés aux commandes sous promotion (`promotion_id IS NOT NULL`).
  * Persistance des dates cibles (`target_start_date`, `target_end_date`) et des mesures réelles (`actual_units`, `actual_revenue`, `actual_abs_error`, `actual_pct_error`, `evaluated_at`) sur `SalesForecast`.
  * Endpoints d'évaluation et de rapport de précision prévu vs réalisé, plus intégration au script cron `analytics/run_analytics.py`.
* **Périmètre exclu** : Optimisation tarifaire automatique ou modèle prédictif profond externe.

## 3. Règles métier explicites

* **Jours de fermeture** : `closed_weekdays` accepte des entiers de `0` (lundi) à `6` (dimanche) séparés par des virgules ; `closed_dates` accepte des dates ISO `YYYY-MM-DD` séparées par des virgules. Tout jour fermé est exclu de la série d'apprentissage et contribue `0` unité sur l'horizon futur.
* **Isolation des pics promotionnels** : Par défaut (`exclude_promo_spikes=True`), les quantités vendues sous promotion sont séparées de la demande organique ; lorsqu'un produit possède des ventes organiques, les journées promotionnelles sont ramenées au niveau organique pour éviter le sur-approvisionnement post-campagne.
* **Évaluation a posteriori** : Seules les prévisions échues (`target_end_date < date du jour`) et non encore évaluées (`evaluated_at IS NULL`) sont comparées aux ventes réelles des commandes non annulées/refusées sur `[target_start_date, target_end_date]`.
* **Biais de prévision** : Le rapport expose le biais moyen (`moyenne(prévu - réalisé)`) afin d'alerter si le moteur sur-prévoit ou sous-prévoit durablement.

## 4. Modèles de données et politique de conservation

* **Tables SQLAlchemy modifiées** :
  * `shop_settings` : ajout de `closed_weekdays` (`String(30)`) et `closed_dates` (`Text`).
  * `sales_forecasts` : ajout de `target_start_date` (`Date`, indexé), `target_end_date` (`Date`, indexé), `actual_units` (`Numeric(12, 2)`), `actual_revenue` (`Numeric(12, 2)`), `actual_abs_error` (`Numeric(12, 2)`), `actual_pct_error` (`Numeric(8, 2)`), `evaluated_at` (`DateTime(timezone=True)`, indexé) avec contraintes `CHECK` de non-négativité.
* **Migration Alembic** : `a1f8e3b92c64_forecast_actuals_and_closed_days.py` (révision parente `f3b9c2d41a87`), vérifiée en `upgrade head`, `alembic check` et `downgrade base`.
* **Politique de conservation** : Les prévisions évaluées restent couvertes par la fenêtre d'historique analytique sans donnée personnelle client.

## 5. Permissions et sécurité

* **Permissions réutilisées** :
  * `analytics_ml:forecasts_sales:read` pour consulter `GET /api/analytics/forecasts/accuracy` et `GET /api/analytics/forecasts/history`.
  * `analytics_ml:ml:refresh` pour déclencher `POST /api/analytics/forecasts/evaluate`.
  * `core_auth:settings:manage` pour modifier `closed_weekdays` et `closed_dates` via `PATCH /api/settings`.
* **Contrôles de sécurité** : Validation stricte Pydantic des jours (`0..6`) et des dates ISO (`YYYY-MM-DD`).

## 6. Contrat API et OpenAPI

* **Tag OpenAPI** : `Tableau de Bord et Analytique` (module `analytics_ml`) et `Paramètres Atelier` (module `core_auth`).
* **Endpoints ajoutés ou enrichis** :
  * `PATCH /api/settings` (`200`, `422`) : accepte `closed_weekdays` et `closed_dates`.
  * `GET /api/analytics/forecasts/sales` (`200`) : supporte `exclude_promo_spikes` et expose `closed_days_excluded`, `open_horizon_days`, `promo_adjusted_days`.
  * `POST /api/analytics/forecasts/evaluate` (`200`) : évalue les prévisions échues par rapport aux ventes réelles.
  * `GET /api/analytics/forecasts/accuracy` (`200`) : retourne les métriques agrégées prévu vs réalisé (MAE, MAPE, biais) et l'historique évalué.

## 7. Plan de tests et critères d'acceptation

* Validation du format de `closed_weekdays` et `closed_dates` sur `PATCH /api/settings`.
* Vérification qu'un jour fermé configuré n'est pas compté comme zéro demande dans l'historique et réduit `open_horizon_days` sur l'horizon futur.
* Vérification qu'un pic promotionnel isolé ne gonfle pas la prévision organique lorsque `exclude_promo_spikes=True`.
* Vérification de `POST /api/analytics/forecasts/evaluate` et `GET /api/analytics/forecasts/accuracy` sur une prévision échue confrontée à des ventes réelles connues.

