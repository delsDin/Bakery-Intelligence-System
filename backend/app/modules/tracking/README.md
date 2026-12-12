# Module `tracking` : Suivi Comportemental Utilisateur

## 1. Besoin métier et périmètre
* **Type** : Optionnel activable (`required=False`).
* **Objectif** : Collecter les signaux comportementaux (pages vues, produits consultés, temps passé, clics, recherches, panier, visites de liens promo) afin d'optimiser la boutique et préparer les données avant l'entraînement ML avancé.
* **Dépendances** : `catalog`, `customers`.

## 2. Règles métier
* Collecte unitaire et par lot (jusqu'à 50 événements) ouverte aux sessions anonymes et aux clients connectés, protégée par rate limiting.
* Rattachement rétroactif d'une session anonyme (`POST /api/tracking/link-session` ou lors d'une commande) à la fiche client.
* Purge automatique selon `RETENTION_BEHAVIOR_EVENTS_DAYS` (défaut 180 jours) pour éviter l'accumulation.

## 3. Modèles, endpoints et permissions
* **Modèles** : `UserBehaviorEvent`, `BehaviorEventType`.
* **Endpoints** : `/api/tracking/events`, `/api/tracking/events/batch`, `/api/tracking/link-session`, `/api/tracking/analytics/summary`, `/api/tracking/analytics/customers/{customer_id}`.
* **Permissions** : `tracking:analytics:read`.
* **Tests associés** : `tests/test_behavior_and_guest_checkout.py`, `tests/test_modular_engine.py`.
