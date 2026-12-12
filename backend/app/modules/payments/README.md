# Module `payments` : Paiements, Acomptes et Soldes

## 1. Besoin métier et périmètre
* **Type** : Optionnel activable (`required=False`).
* **Objectif** : Suivre les encaissements espèces et Mobile Money, acomptes partiels et soldes restants dus.
* **Dépendances** : `orders`.

## 2. Règles métier
* Vérification des moyens de paiement actifs dans `shop_settings`.
* Verrouillage transactionnel (`with_for_update`), garde-fou anti surpaiement et recalcul atomique de `paid_amount` et `balance_due`.
* Blocage strict de tout nouvel encaissement ou modification de paiement sur une commande `annulee` ou `refusee`.

## 3. Modèles, endpoints et permissions
* **Modèles** : `Payment`, `PaymentMethod`, `PaymentStatus`.
* **Endpoints** : `/api/payments/*`.
* **Permissions** : `payments:read`, `payments:record`, `payments:update`.
* **Tests associés** : `tests/test_compliance.py`, `tests/test_production_hardening.py`, `tests/test_mobile_money_provider.py`.
