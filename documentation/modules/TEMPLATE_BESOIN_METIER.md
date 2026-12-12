# Gabarit obligatoire de définition des besoins métier d'un module

Tout nouveau module ajouté au moteur backend doit faire l'objet de cette fiche validée **avant** d'écrire la première ligne de code.

## 1. Identité et activation du module

* **Nom technique** : `nom_du_module` (dossier `backend/app/modules/<nom_du_module>/`)
* **Nom fonctionnel** : Titre métier clair
* **Caractère** : Obligatoire (`required=True`) ou Optionnel activable (`required=False`)
* **Dépendances déclarées** : Liste des modules dont ce module dépend (ex. `orders`, `catalog`)

## 2. Besoins métier et objectifs

* **Problème résolu pour l'atelier** : Description concrète de la valeur métier apportée.
* **Acteurs concernés** : Visiteur public, Client authentifié, Personnel (`admin`, `commercial`, `production`, `stocks_finances`, `livreur`).
* **Périmètre inclus** : Ce que le module prend en charge.
* **Périmètre exclu** : Ce que le module ne fait pas (pour garder un moteur léger).

## 3. Règles métier explicites

* Règle 1 : Contrainte métier, calcul ou invariant à garantir.
* Règle 2 : Transitions d'état, validations, garde-fous anti-fraude ou anti-conflit.

## 4. Modèles de données et politique de conservation

* **Tables SQLAlchemy** : Liste des tables, clés étrangères nommées, contraintes `CHECK` et index composites.
* **Migration Alembic** : Vérifiée en `upgrade head` et `downgrade base` (compatible PostgreSQL et SQLite).
* **Politique de conservation** : Durée de rétention, archivage ou purge prévue pour éviter l'accumulation.

## 5. Permissions et sécurité

* **Permissions granulaires déclarées** (`permissions.py`) : Liste des codes `module:ressource:action` et rôles par défaut.
* **Contrôles de sécurité** : Validation Pydantic, rate limiting, journalisation `AuditLog`, protection anti-IDOR.

## 6. Contrat API et OpenAPI

* **Endpoints exposés** : Méthodes, chemins, codes de statut attendus (`200`, `201`, `400`, `401`, `403`, `404`, `409`, `422`).
* **Tag OpenAPI** : Nom et description du tag déclaré dans `manifest.py`.

## 7. Plan de tests et critères d'acceptation

* Cas nominaux couverts.
* Cas limites, erreurs de validation et conflits.
* Tests de permissions / isolation RBAC et désactivation du module (`DISABLED_MODULES`).

