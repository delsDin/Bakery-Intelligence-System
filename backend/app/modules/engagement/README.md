# Module `engagement` : Fidélité, Favoris et Avis Clients

## 1. Besoin métier et périmètre
* **Type** : Optionnel activable (`required=False`).
* **Objectif** : Fidéliser les clients via une liste de favoris, des avis modérés et un programme de récompenses par paliers.
* **Dépendances** : `catalog`, `customers`, `orders`.

## 2. Règles métier
* Ajout de favoris idempotent, modération administrateur obligatoire avant affichage public des avis.
* Déblocage automatique de récompenses de fidélité selon les seuils configurés dans `shop_settings`.

## 3. Modèles, endpoints et permissions
* **Modèles** : `CustomerFavorite`, `ProductReview`, `LoyaltyReward`.
* **Endpoints** : `/api/engagement/*`.
* **Permissions** : `engagement:reviews:moderate`.
* **Tests associés** : `tests/test_operational_workflows.py`.
