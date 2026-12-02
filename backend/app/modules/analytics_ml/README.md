# Module `analytics_ml` : Tableau de Bord, Exports et Data Science / ML

## 1. Besoin métier et périmètre
* **Type** : Optionnel activable (`required=False`).
* **Objectif** : Fournir les KPI de pilotage, exports CSV/Excel, analyses statistiques légères (RFM, prévisions, recommandations), évaluation a posteriori prévu vs réalisé et contrôle de maturité des données avant tout modèle ML avancé.
* **Dépendances** : `orders`.

## 2. Règles métier
* Approche collecte avant entraînement : `GET /api/analytics/data-readiness` mesure objectivement le volume d'ordres, la profondeur historique, la rétention client et les événements comportementaux avant d'autoriser des modèles avancés.
* Modèles légers sans dépendance lourde utilisables dès les premières semaines (démarrage à froid, saisonnalité hebdomadaire, exclusion des jours de fermeture `closed_weekdays`/`closed_dates`, isolation des pics promotionnels et backtesting MAE/MAPE).
* Évaluation prévu vs réalisé automatisée (`POST /api/analytics/forecasts/evaluate`, `GET /api/analytics/forecasts/accuracy` et cron `analytics/run_analytics.py`) mesurant la MAE, la MAPE et le biais moyen sur les prévisions échues (fiche `documentation/modules/forecast_evaluation_and_calendar.md`).

## 3. Modèles, endpoints et permissions
* **Modèles** : `CustomerSegment`, `SalesForecast`.
* **Endpoints** : `/api/analytics/*`, `/api/analytics/forecasts/evaluate`, `/api/analytics/forecasts/accuracy`, `/api/analytics/data-readiness`.
* **Permissions** : `analytics_ml:dashboard:read`, `analytics_ml:exports:orders:read`, `analytics_ml:exports:finance:read`, `analytics_ml:segments:read`, `analytics_ml:forecasts_sales:read`, `analytics_ml:forecasts_ingredients:read`, `analytics_ml:promotions:read`, `analytics_ml:ml:refresh`.
* **Tests associés** : `tests/test_ml_analytics.py`, `tests/test_forecast_evaluation_and_calendar.py`, `tests/test_reporting_and_security.py`, `tests/test_modular_engine.py`.
