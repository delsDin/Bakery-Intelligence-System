# Module `analytics_ml` : Tableau de Bord, Exports et Data Science / ML

## 1. Besoin métier et périmètre
* **Type** : Optionnel activable (`required=False`).
* **Objectif** : Fournir les KPI de pilotage, exports CSV/Excel, analyses statistiques légères (RFM, prévisions, recommandations) et un contrôle de maturité des données avant tout modèle ML avancé.
* **Dépendances** : `orders`.

## 2. Règles métier
* Approche collecte avant entraînement : `GET /api/analytics/data-readiness` mesure objectivement le volume d'ordres, la profondeur historique, la rétention client et les événements comportementaux avant d'autoriser des modèles avancés.
* Modèles légers sans dépendance lourde utilisables dès les premières semaines (démarrage à froid, saisonnalité hebdomadaire, backtesting MAE/MAPE).

## 3. Modèles, endpoints et permissions
* **Modèles** : `CustomerSegment`, `SalesForecast`.
* **Endpoints** : `/api/analytics/*`, `/api/analytics/data-readiness`.
* **Permissions** : `analytics_ml:dashboard:read`, `analytics_ml:exports:read`, `analytics_ml:ml:read`, `analytics_ml:ml:refresh`.
* **Tests associés** : `tests/test_ml_analytics.py`, `tests/test_reporting_and_security.py`, `tests/test_modular_engine.py`.
