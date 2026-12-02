# Module `production_inventory` : Recettes, Coûts de Production, Planning et Stocks

## 1. Besoin métier et périmètre
* **Type** : Optionnel activable (`required=False`).
* **Objectif** : Calculer le coût de revient réel de chaque produit à partir de sa recette, anticiper les besoins matières premières, planifier les fournées atelier avec contrôle de capacité et suivre les stocks.
* **Dépendances** : `catalog`.

## 2. Règles métier
* Calcul du coût unitaire ingrédients + emballage et estimation de marge brute.
* Verrouillage transactionnel (`with_for_update`) sur chaque mouvement de stock (`IN`, `OUT`, `ADJUSTMENT`, `WASTE`) et blocage en cas de stock insuffisant.
* Déstockage automatique optionnel au passage d'une commande en préparation.
* Planning de fabrication atelier : contrôle de capacité journalière (`max_units`, `max_batches`), affectation à des opérateurs `production`/`admin`, suivi d'avancement étape par étape avec auto-démarrage et génération idempotente depuis les commandes actives (fiche `documentation/modules/production_planning.md`).

## 3. Modèles, endpoints et permissions
* **Modèles** : `Ingredient`, `Recipe`, `RecipeItem`, `StockMovement`, `StockMovementType`, `ProductionDailyCapacity`, `ProductionBatch`, `ProductionBatchStatus`, `ProductionStep`, `ProductionStepStatus`, `ProductionSlot`.
* **Endpoints** : `/api/recipes/*`, `/api/inventory/*`, `/api/production/*`.
* **Permissions** : `production_inventory:ingredients:read`, `production_inventory:ingredients:manage`, `production_inventory:recipes:manage`, `production_inventory:stock:manage`, `production_inventory:planning:read`, `production_inventory:planning:manage`.
* **Tests associés** : `tests/test_operational_workflows.py`, `tests/test_production_hardening.py`, `tests/test_production_planning.py`.
