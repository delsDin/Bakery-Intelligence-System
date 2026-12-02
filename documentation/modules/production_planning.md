# Fiche de besoin métier : Planning de fabrication atelier

Extension fonctionnelle du module `production_inventory` répondant au Point 1 de l'audit métier (`documentation/audit_complet_6_axes_backend.md`).

## 1. Identité et activation du module

* **Nom technique** : `production_inventory` (extension dans `backend/app/modules/production_inventory/`)
* **Nom fonctionnel** : Planning de fabrication atelier (fournées, affectations, avancement et capacité journalière)
* **Caractère** : Optionnel activable (`required=False`, désactivable via `DISABLED_MODULES=production_inventory`)
* **Dépendances déclarées** : `catalog` (et intégration avec `orders` et `core_auth`)

## 2. Besoins métier et objectifs

* **Problème résolu pour l'atelier** : Permettre au chef pâtissier et aux opérateurs de planifier les fournées par date et créneau (`matin`, `apres_midi`, `soir`), d'affecter chaque fournée ou étape à un opérateur qualifié, de suivre l'avancement étape par étape (pesée, façonnage, cuisson, finition), de contrôler la capacité journalière de l'atelier et de générer automatiquement les fournées à partir des commandes confirmées.
* **Acteurs concernés** : Personnel (`admin`, `production` en lecture/gestion ; `commercial` et `stocks_finances` en consultation).
* **Périmètre inclus** :
  * Capacité journalière configurable par date (`max_units`, `max_batches`).
  * Création, modification, affectation et annulation de fournées (`ProductionBatch`).
  * Étapes de fabrication ordonnées (`ProductionStep`) avec initialisation automatique de 4 étapes standard si aucune liste personnalisée n'est fournie.
  * Suivi des quantités produites, des pertes de fabrication (`waste_quantity`) et du taux d'avancement (`progress_percent`).
  * Génération automatique des fournées manquantes à partir des commandes confirmées ou en préparation.
  * Synthèse journalière de charge (taux d'utilisation de la capacité et charge par opérateur).
* **Périmètre exclu** : Ordonnancement automatique par machine/four à la minute près et suivi temps réel IoT de température.

## 3. Règles métier explicites

* **Garde de capacité journalière** : Si une capacité journalière est définie pour `production_date`, toute création ou augmentation de quantité dépassant `max_units` ou `max_batches` (hors fournées annulées) est rejetée avec HTTP `409 Conflict`, sauf dépassement explicitement forcé par un `admin` (`force_over_capacity=True`).
* **Validation de l'affectation opérateur** : Un opérateur affecté (`assigned_user_id`) doit exister, être actif (`is_active=True`) et posséder le rôle `production` ou `admin` (rejet `400` sinon).
* **Machine à états stricte des fournées** :
  * `planifiee` vers `en_cours` ou `annulee`.
  * `en_cours` vers `terminee` ou `annulee`.
  * `terminee` et `annulee` sont terminaux (toute transition ultérieure est rejetée avec `400`).
  * La clôture (`terminee`) exige que toutes les étapes soient `terminee` ou `ignoree`, sauf si `auto_complete_steps=True` est explicitement demandé.
* **Synchronisation étapes et fournée** : Passer une étape en `en_cours` démarre automatiquement une fournée encore `planifiee`. Aucune étape ne peut être modifiée sur une fournée `terminee` ou `annulee`.
* **Génération idempotente depuis commandes** : La génération depuis commandes soustrait les quantités déjà planifiées (non annulées) pour le même produit à la même date afin d'éviter les doublons de fournées.

## 4. Modèles de données et politique de conservation

* **Tables SQLAlchemy** :
  * `production_daily_capacities` : capacité journalière unique par `production_date` avec contraintes `CHECK` (`max_units > 0`, `max_batches > 0`).
  * `production_batches` : fournées avec `batch_code` unique indexé, clés étrangères indexées (`product_id`, `order_id`, `assigned_user_id`), index composite `(production_date, status)` et contraintes `CHECK` (`planned_quantity > 0`, `produced_quantity >= 0`, `waste_quantity >= 0`, `priority BETWEEN 1 AND 5`).
  * `production_steps` : étapes ordonnées avec FK indexées (`batch_id`, `assigned_user_id`), contrainte unique `(batch_id, step_order)` et contraintes `CHECK` (`step_order >= 1`, `estimated_minutes IS NULL OR estimated_minutes > 0`).
* **Migration Alembic** : `f3b9c2d41a87_production_planning_tables.py` (révision parente `d7a3f5c82e14`), vérifiée en `upgrade head`, `alembic check` et `downgrade base`.
* **Politique de conservation** : Les fournées terminées servent à l'historique qualité et aux statistiques de perte de l'atelier ; aucune donnée personnelle sensible n'y est stockée.

## 5. Permissions et sécurité

* **Permissions granulaires déclarées** (`backend/app/modules/production_inventory/permissions.py`) :
  * `production_inventory:planning:read` : consulter le planning, les capacités et la synthèse journalière (`admin`, `production`, `commercial`, `stocks_finances`).
  * `production_inventory:planning:manage` : gérer les capacités, créer/modifier/affecter des fournées et mettre à jour les étapes (`admin`, `production`).
* **Contrôles de sécurité** : Validation stricte Pydantic, verrouillage transactionnel `with_for_update()` sur la capacité lors de la planification, journalisation `AuditLog` sur les créations, affectations, changements de statut et mises à jour de capacité.

## 6. Contrat API et OpenAPI

* **Tag OpenAPI** : `Planning de Production` (déclaré dans `production_inventory/manifest.py`).
* **Endpoints exposés** :
  * `GET /api/production/capacities` (`200`) : liste paginée des capacités journalières.
  * `PUT /api/production/capacities/{production_date}` (`200`) : crée ou met à jour la capacité d'une date.
  * `GET /api/production/planning/daily-summary` (`200`) : synthèse journalière de charge, capacité restante et répartition par opérateur.
  * `POST /api/production/planning/generate-from-orders` (`201`) : génère automatiquement les fournées manquantes depuis les commandes actives.
  * `GET /api/production/batches` (`200`) : liste paginée et filtrable des fournées.
  * `POST /api/production/batches` (`201`, `400`, `404`, `409`) : crée une fournée avec contrôle de capacité.
  * `GET /api/production/batches/{batch_id}` (`200`, `404`) : détail complet d'une fournée et de ses étapes.
  * `PATCH /api/production/batches/{batch_id}` (`200`, `400`, `404`, `409`) : met à jour l'affectation, le créneau, la priorité ou la quantité planifiée.
  * `POST /api/production/batches/{batch_id}/status` (`200`, `400`, `404`) : fait évoluer le statut de la fournée (`en_cours`, `terminee`, `annulee`).
  * `PATCH /api/production/batches/{batch_id}/steps/{step_id}` (`200`, `400`, `404`) : fait avancer une étape ou réaffecte son opérateur.

## 7. Plan de tests et critères d'acceptation

* Configuration de capacité journalière, création de fournée, contrôle de dépassement `409` et dérogation `admin`.
* Validation de l'affectation opérateur (rejet d'un rôle non production).
* Avancement étape par étape (auto-démarrage de la fournée, calcul de `progress_percent`, refus de clôture si étape incomplète, clôture avec `produced_quantity` et `waste_quantity`).
* Génération automatique idempotente depuis commandes confirmées et synthèse journalière par opérateur.
* Contrôle RBAC (`commercial` autorisé en lecture, refusé en écriture `403`).

