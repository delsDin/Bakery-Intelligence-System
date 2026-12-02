# Feuille de route Data Science et Machine Learning : Bakery Intelligence System

**Objectif :** Présenter l'état actuel des fonctionnalités analytiques et prédictives du backend, distinguer les améliorations intégrables immédiatement (sans dépendance lourde ni volume historique massif) de celles qui nécessitent plusieurs mois de données réelles d'exploitation.

## 1. État actuel des modules analytiques et ML

Les cinq modules prévus par la section 5 du cahier des charges disposent d'une première implémentation fonctionnelle, légère en mémoire (adaptée à un VPS de 512 Mo de RAM) et couverte par des tests automatisés :

* **Segmentation RFM** : `GET /api/analytics/segments` (lecture seule) et `POST /api/analytics/segments/refresh` (persistance dans `customer_segments`).
* **Prévision des ventes** : `GET /api/analytics/forecasts/sales` et `POST /api/analytics/forecasts/sales/refresh` (persistance dans `sales_forecasts`), basés sur une moyenne pondérée et une tendance linéaire amortie.
* **Prévision des matières premières** : `GET /api/analytics/forecasts/ingredients`, croisant les prévisions de ventes avec les recettes et les stocks courants.
* **Recommandations produits** : `GET /api/products/{product_id}/recommendations` (accès public), basé sur la co-occurrence de panier (`co_occurrence_count`, `confidence`, `lift`).
* **Évaluation des promotions** : `GET /api/analytics/promotions`, comparant chiffre d'affaires, remises, marge brute estimée et écart de panier moyen par rapport aux commandes hors promotion.
* **Exécution périodique** : script batch planifiable par cron (`analytics/run_analytics.py`).

## 2. Améliorations intégrées (court terme, 100 %)

Ces six évolutions ont été intégrées, migrées (`0a4fecde7f9d_ml_enhancements_history_and_drift.py`) et couvertes par des tests automatisés :

* [x] **1. Recommandations personnalisées par client (`GET /api/customers/me/recommendations`)** : exploitent l'historique d'achats et les favoris du client connecté via la matrice de co-occurrence.
* [x] **2. Gestion du démarrage à froid (*cold start*)** : repli automatique sur les meilleures ventes de la catégorie (`category_bestseller`) puis du catalogue global (`global_bestseller`).
* [x] **3. Saisonnalité hebdomadaire légère** : coefficients par jour de la semaine appliqués automatiquement dès 14 jours d'historique dans la prévision des ventes.
* [x] **4. Backtesting léger (`MAE`, `MAPE`) et historisation des prévisions** : métriques persistées dans `sales_forecasts` sans écrasement des exécutions précédentes et consultables via `GET /api/analytics/forecasts/history`.
* [x] **5. Marge de sécurité et taux de perte (`WASTE`)** : taux de perte historique calculé depuis `stock_movements` et marge de sécurité paramétrable (`safety_margin_pct`, défaut 10 %) sur `GET /api/analytics/forecasts/ingredients`.
* [x] **6. Détection de migration RFM (alerte attrition / *churn*)** : suivi de `previous_segment_label`, indicateurs `segment_changed` et `churn_alert`, et filtre `?churn_only=true` sur `GET /api/analytics/segments`.
* [x] **7. Deux assistants intelligents distincts (client et personnel)** : `POST /api/assistant/customer` (catalogue, promotions, livraison, recommandations, commandes et fidélité personnelles si connecté, sans aucune fuite interne) et `POST /api/assistant/staff` (cloisonnement strict par rôle RBAC sur stocks, production, finances, RFM, promotions et prévisions, avec journalisation dans `audit_logs`).

## 3. Améliorations à reporter après collecte de données réelles (3 à 12 mois)

Ces évolutions requièrent un volume réel suffisant pour produire des résultats fiables et éviter le surapprentissage (*overfitting*) :

1. **Modèles ML supervisés avancés pour la prévision des ventes** :
   * Entraînement de modèles `scikit-learn` (Gradient Boosting, Random Forest ou séries temporelles saisonnières) intégrant jours fériés, fêtes calendaires (Noël, Saint-Valentin, Tabaski, Fête des Mères), promotions actives et effets de fin de mois.
   * Prérequis : 6 à 12 mois d'historique réel de ventes.
2. **Segmentation RFM par quantiles dynamiques ou clustering `K-Means`** :
   * Remplacement des seuils métier fixes par des quantiles calculés dynamiquement ou un clustering non supervisé sur variables standardisées.
   * Prérequis : au moins 50 à 100 clients actifs récurrents.
3. **Optimisation prescriptive des promotions (élasticité-prix et incrémentalité)** :
   * Estimation de l'élasticité de la demande au prix afin de recommander le taux de remise optimal et les segments cibles sans cannibaliser la marge.
   * Prérequis : historique d'au moins 10 à 15 campagnes promotionnelles comparables.
4. **Assistant intelligent conversationnel** :
   * Endpoint permettant au gérant de poser des questions en langage naturel sur ses ventes, stocks et marges via un LLM connecté à des outils SQL en lecture seule.
   * Prérequis : validation du budget API externe (hors enveloppe hébergement VPS de 10 000 à 20 000 FCFA/mois).

## 4. Recommandation de priorisation

* **Court terme (maintenant)** : intégrer tout ou partie des 6 améliorations légères de la section 2 (ou passer directement au frontend React.js pour commencer à collecter de vraies données dès que possible).
* **Moyen terme (après 3 à 6 mois d'exploitation)** : activer le pipeline `scikit-learn` et le backtesting complet sur les données réelles de l'atelier.

