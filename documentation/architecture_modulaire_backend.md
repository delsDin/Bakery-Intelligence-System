# Architecture modulaire du moteur Backend

## 1. Principes directeurs

Le backend de Bakery Intelligence System est conçu comme un **moteur léger et modulaire** sur lequel plusieurs profils de frontend peuvent être branchés selon les besoins réels de chaque atelier.

* **Moteur léger** : FastAPI, SQLAlchemy 2.0, PostgreSQL 16 et Uvicorn asynchrone sans dépendance lourde obligatoire.
* **Architecture par domaines autonomes (`backend/app/modules/`)** : chaque module regroupe ses propres modèles, schémas, règles métier/services, routeurs API, permissions granulaires, manifeste déclaratif (`manifest.py`) et documentation métier (`README.md`).
* **Activation à la carte** : les modules optionnels peuvent être désactivés via `DISABLED_MODULES` (et la commande sans compte via `FEATURE_GUEST_CHECKOUT=false`). Le frontend découvre dynamiquement les fonctionnalités actives via `GET /api/modules`.
* **Sécurité décentralisée par module** : chaque module déclare ses propres `PermissionSpec` dans `permissions.py` (enregistrées automatiquement dans `permission_registry` et consultables via `GET /api/users/permissions`), applique ses propres validations Pydantic, ses propres règles d'audit et ses propres tests.
* **Documentation OpenAPI maintenable** : les tags OpenAPI sont agrégés automatiquement depuis les manifestes des modules et le contrat complet est exportable en JSON via `backend/scripts/export_openapi.py` vers `documentation/openapi.json`.
* **Définition métier préalable** : tout nouveau module doit d'abord faire l'objet d'une fiche validée suivant le gabarit `documentation/modules/TEMPLATE_BESOIN_METIER.md`.
* **Politique de conservation et sauvegardes** : `backend/app/core/retention.py` applique des durées de rétention configurables (événements comportementaux, notifications, prévisions anciennes, sessions assistant expirées, preuves photo et archivage JSONL des journaux d'audit) en complément des sauvegardes PostgreSQL.
* **Collecte avant ML avancé** : `GET /api/analytics/data-readiness` contrôle objectivement le volume et la profondeur des données collectées avant d'entraîner des modèles avancés.

## 2. Catalogue des 14 modules

### Modules socles obligatoires (`required=True`)

* `core_auth` : authentification JWT, comptes personnel, rôles cumulables, audit, politique de rétention, paramètres atelier et découverte des modules (`/api/modules`).
* `customers` : fiches clients CRM, carnet d'adresses et notifications.
* `catalog` : catégories, produits, options de personnalisation, compression WebP et galerie.
* `orders` : commandes multicanales, machine à états, historisation des coûts et commande invité (activable via `FEATURE_GUEST_CHECKOUT`).

### Modules optionnels activables (`required=False`)

* `payments` (dépend de `orders`) : paiements espèces et Mobile Money, acomptes et soldes.
* `promotions` (dépend de `catalog`, `orders`) : campagnes, coupons, liens de promotion partageables et validation panier.
* `production_inventory` (dépend de `catalog`) : ingrédients, recettes, coûts de revient et mouvements de stock.
* `procurement_finance` (dépend de `production_inventory`) : fournisseurs, achats CUMP et dépenses.
* `deliveries` (dépend de `orders`) : zones tarifaires, livreurs, portail livreur PIN et suivi GPS temps réel.
* `engagement` (dépend de `catalog`, `customers`, `orders`) : favoris, avis modérés et fidélité.
* `referrals` (dépend de `customers`, `orders`) : parrainage et portefeuille interne non retirable.
* `tracking` (dépend de `catalog`, `customers`) : suivi comportemental utilisateur et analyses d'engagement.
* `analytics_ml` (dépend de `orders`) : tableau de bord, exports CSV/Excel, RFM, prévisions et maturité ML (`data-readiness`).
* `assistants_whatsapp` (dépend de `catalog`, `orders`) : assistant client conversationnel, assistant staff avec confirmation humaine et WhatsApp Cloud API.

