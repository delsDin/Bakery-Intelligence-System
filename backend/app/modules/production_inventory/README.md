# Module `production_inventory` : Recettes, Coûts de Production et Stocks

## 1. Besoin métier et périmètre
* **Type** : Optionnel activable (`required=False`).
* **Objectif** : Calculer le coût de revient réel de chaque produit à partir de sa recette, anticiper les besoins matières premières de l'atelier et suivre les stocks.
* **Dépendances** : `catalog`.

## 2. Règles métier
* Calcul du coût unitaire ingrédients + emballage et estimation de marge brute.
* Verrouillage transactionnel (`with_for_update`) sur chaque mouvement de stock (`IN`, `OUT`, `ADJUSTMENT`, `WASTE`) et blocage en cas de stock insuffisant.
* Déstockage automatique optionnel au passage d'une commande en préparation.

## 3. Modèles, endpoints et permissions
* **Modèles** : `Ingredient`, `Recipe`, `RecipeItem`, `StockMovement`, `StockMovementType`.
* **Endpoints** : `/api/recipes/*`, `/api/inventory/*`.
* **Permissions** : `production_inventory:ingredients:read`, `production_inventory:ingredients:manage`, `production_inventory:recipes:manage`, `production_inventory:stock:manage`.
* **Tests associés** : `tests/test_operational_workflows.py`, `tests/test_production_hardening.py`.
