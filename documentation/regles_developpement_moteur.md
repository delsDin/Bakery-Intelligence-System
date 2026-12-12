# Règles de développement du moteur Backend

Ce document définit les règles d'ingénierie obligatoires pour concevoir, faire évoluer et maintenir le moteur backend de Bakery Intelligence System. Toute évolution de code, de schéma de base de données ou de module métier doit s'y conformer.

## 1. Principes fondamentaux du moteur

* **Moteur léger** : privilégier des briques simples, performantes et sans infrastructure superflue (FastAPI, SQLAlchemy 2.0, PostgreSQL 16, Uvicorn asynchrone). Ne jamais introduire de dépendance lourde (broker, file distribuée, framework ML lourd) sans besoin mesuré en production.
* **Indépendance vis à vis du frontend** : le backend agit comme un moteur complet et autonome exposant ses capacités actives (`GET /api/modules`) et son contrat OpenAPI (`documentation/openapi.json`) afin de pouvoir brancher plusieurs profils de frontend selon l'atelier.
* **Activation à la carte** : toute fonctionnalité non essentielle au socle minimal doit être conçue comme un module optionnel activable ou désactivable (`DISABLED_MODULES`) ou une option dédiée (`FEATURE_*`), sans casser les modules actifs.

## 2. Définition préalable des besoins métier

* **Aucun code avant validation métier** : avant de créer un nouveau module ou une extension majeure, rédiger et valider sa fiche métier en suivant le gabarit `documentation/modules/TEMPLATE_BESOIN_METIER.md`.
* La fiche doit expliciter le problème atelier résolu, les acteurs et rôles concernés, le périmètre inclus et exclu, les règles de gestion, les modèles et leur durée de conservation, les permissions, le contrat API et le plan de tests.

## 3. Architecture modulaire (`backend/app/modules/<domaine>/`)

Chaque module métier vit dans son propre sous-package autonome sous `backend/app/modules/<domaine>/` et regroupe exclusivement ses propres responsabilités :

* `manifest.py` : déclare `MANIFEST = ModuleManifest(...)` (identifiant, nom fonctionnel, description, `required`, `dependencies`, `openapi_tags`, `permissions`, `routers`).
* `permissions.py` : déclare les codes de permissions granulaires (`domaine:ressource:action`) et les rôles cumulables autorisés par défaut via `PermissionSpec`.
* `models.py` (ou sous-fichiers `*_models.py` agrégés dans `models.py`) : modèles SQLAlchemy du domaine, ré-exportés dans `app/models/__init__.py` pour Alembic.
* `schemas.py` : schémas Pydantic d'entrée et de sortie (validation stricte et typage OpenAPI).
* `service.py` (ou sous-fichiers spécialisés) : règles métier, invariants, calculs et transactions.
* `router.py` (ou sous-fichiers `*_router.py`) : endpoints FastAPI protégés par `require_module("<domaine>")` (si optionnel) et `require_permission(...)`.
* `README.md` : documentation métier synthétique du module (besoin, règles, modèles, endpoints, permissions, tests associés).

### Règles de frontières entre modules
* Les modules socles obligatoires (`core_auth`, `customers`, `catalog`, `orders`) ne peuvent pas être désactivés.
* Un module optionnel déclare ses `dependencies` dans `manifest.py` ; si une dépendance est désactivée, le module dépendant est automatiquement désactivé en cascade.
* L'enregistrement des manifestes passe exclusivement par `register_all_modules()` dans `app/modules/__init__.py` afin d'éviter tout import circulaire entre modèles et routeurs.

## 4. Conventions de nommage, code et documentation Python

* **Nommage métier exclusif** : ne jamais mentionner de numéro de phase, de sprint, de priorité ou d'identifiant de tâche (ex. `phase2`, `p0`, `p1`, `tache_3`, `mvp`, `f01`) dans les noms de fichiers Python, les noms de classes, les noms de fonctions, les variables, les docstrings ou les commentaires. Chaque nom doit refléter directement le domaine métier.
* **Docstrings obligatoires** : chaque fichier Python commence par une docstring module claire expliquant son rôle métier ; chaque classe et fonction publique possède une docstring concise. Ne pas mentionner de noms de fichiers dans les docstrings ou commentaires internes.
* **Formatage textuel propre** : pas d'emojis ni de tirets séparateurs dans le code, les commentaires ou la documentation technique.
* **Typage statique strict** : le code doit passer `uvx pyright` avec exactement `0 errors, 0 warnings, 0 informations`.

## 5. Règles API et OpenAPI

* **Typage intégral des réponses** : tout endpoint JSON doit déclarer un `response_model` Pydantic explicite (aucun dictionnaire libre non typé dans OpenAPI).
* **Alignement des tags OpenAPI** : chaque `APIRouter(tags=[...])` doit utiliser exactement le nom de tag déclaré dans `manifest.py` afin que la description du module apparaisse dans Swagger/ReDoc et dans `documentation/openapi.json`.
* **Export OpenAPI versionné** : après toute modification d'endpoint ou de schéma, régénérer `documentation/openapi.json` via `python scripts/export_openapi.py`.
* **Pagination systématique** : toute route retournant une collection potentiellement croissante doit accepter `skip: int = 0` et `limit: int = Query(default=50, le=200)`.
* **Codes HTTP cohérents** : `201` pour une création, `204` pour une suppression, `400` pour une règle métier violée, `401` pour un défaut d'authentification, `403` pour une permission manquante, `404` pour une ressource absente ou un module désactivé, `409` pour un doublon d'unicité (en `POST` comme en `PATCH`), `422` pour une erreur de schéma Pydantic, `429` pour un dépassement de rate limit.

## 6. Règles Base de données et Migrations Alembic

* **Clés étrangères toujours indexées** : toute colonne `ForeignKey` doit porter `index=True` (ou être en tête d'un index composite) et un nom explicite de contrainte sur les migrations récentes.
* **Intégrité en base** : exprimer les invariants numériques et temporels via des `CheckConstraint` nommées (`amount > 0`, `end_date > start_date`, etc.) et utiliser `with_for_update()` sur les mutations concurrentes (stocks, soldes, quotas promo, transitions de statut).
* **Migrations vérifiées** : chaque changement de modèle s'accompagne d'une migration Alembic compatible PostgreSQL et SQLite (`batch_alter_table`), validée par `alembic upgrade head`, `alembic check` (`No new upgrade operations detected`) et `alembic downgrade base`.
* **Nommage des migrations** : le préfixe hexadécimal de révision Alembic est généré automatiquement et ne doit jamais être modifié manuellement une fois appliqué ; le slug descriptif doit décrire le changement métier sans numéro de phase.

## 7. Règles Sécurité et Permissions décentralisées

* **Permissions par module uniquement** : les routeurs doivent protéger leurs endpoints via `Depends(require_permission(...))` (et non `require_roles(...)`) afin que le catalogue `/api/users/permissions` reste la source de vérité unique.
* **Isolation stricte des données** : tout endpoint client filtre explicitement sur `customer.id == current_customer.id` ; les secrets (ex. `delivery_pin`, `guest_access_token`, jetons reset) ne sont jamais exposés à des rôles non autorisés.
* **Défense en profondeur** : comparaison en temps constant (`hmac.compare_digest`) sur les secrets/PIN/signatures, politiques `fail closed` en production (ex. HMAC WhatsApp, `SECRET_KEY`), validation stricte des entrées (URLs d'images, uploads Pillow), limitation de débit sur tous les endpoints publics sensibles et journalisation dans `audit_logs`.

## 8. Politique de conservation, sauvegardes et exploitation

* **Anti accumulation** : toute table à forte croissance (événements comportementaux, notifications, logs, sessions temporaires, prévisions historiques, fichiers preuves) doit être couverte par `backend/app/core/retention.py` avec une durée configurable dans `config.py`.
* **Sauvegardes restaurables** : les dumps PostgreSQL incluent `--clean --if-exists`, sont contrôlés par `gzip -t`, accompagnés de l'archive `/app/media` et testables en isolation via `deployment/scripts/verify_backup_restore.sh`.
* **Conteneur sécurisé** : l'image backend s'exécute sous un utilisateur non privilégié (`appuser`), journalise en JSON structuré avec `X-Request-ID`, et masque les traces internes en cas d'erreur `500`.

## 9. Règles Data Science et Collecte avant ML avancé

* **Collecter avant d'entraîner** : ne jamais activer de modèle ML complexe avant d'avoir atteint les seuils de volume et de profondeur historique mesurés par `GET /api/analytics/data-readiness`.
* **Transparence opérationnelle** : toute prévision exposée doit afficher son niveau de fiabilité (`reliability_tier`), un avertissement explicite si l'historique est insuffisant ou l'erreur élevée, un intervalle d'incertitude et une comparaison à une baseline naïve (`baseline_mae`).

## 10. Règles de tests et validation avant commit

* **Couverture complète par module** : chaque fonctionnalité ou correctif inclut ses tests automatisés couvrant les cas nominaux, les cas limites, les erreurs métier, les conflits `409`, l'isolation RBAC/permissions et le comportement lorsque le module est désactivé.
* **Porte de validation obligatoire avant tout commit** :
  1. `uvx pyright` : `0 errors, 0 warnings, 0 informations`.
  2. `python scripts/export_openapi.py` si les routes ou schémas ont changé.
  3. `alembic upgrade head`, `alembic check` et `alembic downgrade base` si les modèles ont changé.
  4. `.venv/bin/pytest -v` : 100 % des tests passants et `0 warnings`.

