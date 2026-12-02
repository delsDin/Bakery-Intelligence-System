# Module `promotions` : Promotions, Coupons et Liens Partageables

## 1. Besoin métier et périmètre
* **Type** : Optionnel activable (`required=False`).
* **Objectif** : Piloter les campagnes commerciales par codes promo (coupons) ou liens de promotion partageables (`share_token`).
* **Dépendances** : `catalog`, `orders`.

## 2. Règles métier
* Contrôle de validité temporelle (`end_date > start_date`), plafond de réduction en pourcentage (100 %), montant minimum de commande, quota `max_uses` et ciblage produit (`promotion_products`).
* Génération automatique d'un `share_token` unique et résolution publique (`GET /api/promotions/link/{token_or_code}`) avec suivi optionnel de visite.
* Simulation de remise avant commande (`POST /api/promotions/validate`) pour les parcours connecté et invité.

## 3. Modèles, endpoints et permissions
* **Modèles** : `Promotion`, `PromotionProduct`, `DiscountType`.
* **Endpoints** : `/api/promotions/*`, `/api/promotions/link/{token_or_code}`, `/api/promotions/validate`.
* **Permissions** : `promotions:manage`, `promotions:stats`.
* **Tests associés** : `tests/test_compliance.py`, `tests/test_behavior_and_guest_checkout.py`.
