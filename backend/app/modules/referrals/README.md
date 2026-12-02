# Module `referrals` : Parrainage et Portefeuille Interne

## 1. Besoin métier et périmètre
* **Type** : Optionnel activable (`required=False`).
* **Objectif** : Acquérir de nouveaux clients grâce au parrainage offrant crédit interne non retirable, coupon ou cadeau fidélité.
* **Dépendances** : `customers`, `orders`.

## 2. Règles métier
* Anti auto parrainage, un seul parrain par filleul, récompense déclenchée uniquement lorsque la première commande éligible atteint `terminee` et est intégralement payée (`balance_due == 0`).
* Portefeuille strictement non retirable (`wallet_withdrawable=False`), utilisable uniquement sur de futures commandes et remboursé en cas d'annulation.

## 3. Modèles, endpoints et permissions
* **Modèles** : `Referral`, `ReferralRewardType`, `ReferralStatus`, `WalletTransaction`, `WalletTransactionType`.
* **Endpoints** : `/api/referrals/*`.
* **Permissions** : `referrals:supervise`.
* **Tests associés** : `tests/test_referrals_wallet.py`, `tests/test_security_controls.py`.
