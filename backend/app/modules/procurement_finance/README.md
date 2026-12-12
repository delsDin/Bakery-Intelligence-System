# Module `procurement_finance` : Fournisseurs, Achats CUMP et Dépenses

## 1. Besoin métier et périmètre
* **Type** : Optionnel activable (`required=False`).
* **Objectif** : Gérer le référentiel fournisseurs, les achats d'ingrédients avec recalcul automatique du CUMP et les charges opérationnelles de l'atelier.
* **Dépendances** : `production_inventory`.

## 2. Règles métier
* Chaque achat enregistré crédite les stocks ingrédients, recalcule le coût unitaire moyen pondéré (CUMP), crée les mouvements de stock d'entrée et génère automatiquement la dépense associée.
* Contrôle d'unicité des noms de fournisseurs en création et en mise à jour (`409 Conflict`).

## 3. Modèles, endpoints et permissions
* **Modèles** : `Supplier`, `Purchase`, `PurchaseItem`, `Expense`.
* **Endpoints** : `/api/suppliers/*`, `/api/purchases/*`, `/api/expenses/*`.
* **Permissions** : `procurement_finance:suppliers:manage`, `procurement_finance:purchases:manage`, `procurement_finance:expenses:manage`.
* **Tests associés** : `tests/test_operational_workflows.py`, `tests/test_production_hardening.py`.
