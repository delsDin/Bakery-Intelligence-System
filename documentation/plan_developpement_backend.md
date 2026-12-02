# Plan de développement complet du Backend — Bakery Intelligence System

**Projet :** Plateforme de gestion et de vente de produits pâtissiers  
**Stack :** Python 3.12+ · FastAPI · SQLAlchemy 2.0 · Alembic · PostgreSQL 16 · Docker Compose  
**Budget d'exploitation cible :** 10 000 à 20 000 FCFA/mois (VPS Linux)

---

## 1. Objectifs et principes d'architecture

Le backend expose une **API REST** unique consommée par :
1. **L'espace public & client (PWA React.js)** : catalogue, personnalisation, panier, commandes, suivi, profil, notifications.
2. **Le back-office personnel (3 à 5 comptes)** : gestion multicanale des commandes (web, atelier, WhatsApp, téléphone, SMS), recettes, stocks, paiements, livraisons, promotions, dépenses et tableau de bord.
3. **Le module Data Science / ML (Phase 4)** : scripts Python périodiques (Pandas, NumPy, Scikit-learn) alimentant des endpoints analytiques.

### Principes directeurs
- **Intégrité financière et historique** : montants en `NUMERIC(12, 2)`, historisation des prix, coûts de fabrication et options dans `order_items` au moment de la commande.
- **Séparation des responsabilités** : `routers` (HTTP) → `services` (logique métier & transactions) → `models` (persistance SQLAlchemy) → `schemas` (validation Pydantic v2).
- **Sécurité par défaut** : JWT, hachage `bcrypt`, contrôle d'accès par rôles cumulables (`admin`, `commercial`, `production`, `stocks_finances`), journalisation (`audit_logs`) et limitation de débit (*rate limiting*).

---

## 2. Arborescence cible du backend

```text
backend/
├── app/
│   ├── api/
│   │   ├── deps.py                  # Session DB, auth JWT staff/client, require_roles()
│   │   └── routers/                 # Endpoints REST par domaine (/api/*)
│   ├── core/
│   │   ├── config.py                # Settings Pydantic (.env)
│   │   ├── database.py              # Engine SQLAlchemy, SessionLocal, get_db
│   │   ├── security.py              # bcrypt + PyJWT (access & refresh tokens)
│   │   └── logging.py               # Logs structurés JSON (à ajouter)
│   ├── models/                      # Modèles SQLAlchemy 2.0 (13 domaines)
│   ├── schemas/                     # Schémas Pydantic v2 (Create, Update, Out, Filters)
│   ├── services/                    # Logique métier réutilisable & transactions atomiques
│   │   ├── order_service.py         # Calculs, promos, transitions d'état, déstockage
│   │   ├── payment_service.py       # Acomptes, soldes, rapprochement
│   │   ├── inventory_service.py     # Mouvements, alertes, besoins matières premières
│   │   └── analytics_service.py     # Agrégations KPI, rentabilité, exports CSV/Excel
│   ├── seed.py                      # Rôles par défaut + compte administrateur initial
│   └── main.py                      # Point d'entrée FastAPI, CORS, middlewares, /health
├── migrations/                      # Migrations Alembic versionnées
├── tests/                           # Suite Pytest (unitaires + intégration)
├── alembic.ini
├── pyproject.toml
├── Dockerfile
└── .env.example
```

---

## 3. État d'avancement initial

Le socle MVP est déjà initialisé dans `backend/` :
- [x] Configuration projet (`pyproject.toml`, `.env.example`, `Dockerfile`, `deployment/docker-compose.yml`).
- [x] Modèles SQLAlchemy complets (users/roles, customers/addresses, catalog, recipes/ingredients, orders/items, payments, promotions, deliveries, stock_movements, expenses, notifications, audit_logs).
- [x] Authentification JWT staff & client + RBAC cumulable (`require_roles`).
- [x] Endpoints REST MVP opérationnels (13 routeurs montés dans `app/main.py`).
- [x] Premiers tests automatisés (`tests/test_mvp_flow.py` — flux complet validé).

---

## 4. Plan de développement détaillé par phases

### Phase 1 — Consolidation des fondations & MVP (Semaine 1–2)

| Tâche | Description détaillée | Livrable / Critère de validation |
|---|---|---|
| **1.1 Migrations Alembic** | Générer la migration initiale sur PostgreSQL (`alembic revision --autogenerate -m "initial_schema"`), ajouter les contraintes `CHECK` (prix ≥ 0, quantités > 0) et index composites (`orders(status, created_at)`, `orders(customer_id, created_at)`). | `alembic upgrade head` et `downgrade` passent sans erreur sur PostgreSQL 16. |
| **1.2 Couche Services** | Extraire la logique métier des routeurs vers `app/services/` (`order_service.py`, `payment_service.py`, `inventory_service.py`) avec transactions atomiques (`with db.begin():`). | Routeurs allégés ; opérations concurrentes protégées (`SELECT ... FOR UPDATE` sur les stocks et codes promo). |
| **1.3 Auth complète** | Ajouter : refresh token, changement de mot de passe, réinitialisation mot de passe (token temporaire), limitation des tentatives de connexion (*rate limiting* sur `/api/auth/*/login`). | Blocage après N échecs ; rotation sécurisée des tokens. |
| **1.4 Upload d'images** | Endpoint d'upload pour photos produits et galerie réalisations (validation MIME/taille, redimensionnement/compression WebP, stockage local monté en volume Docker ou S3-compatible). | Images compressées servies rapidement sans saturer le VPS. |
| **1.5 Catalogue & Promotions avancés** | Filtrage des promotions par produits/catégories éligibles (`promotion_products`), non-cumul de promos incompatibles, endpoints de modification/désactivation des promos et suppression logique (*soft delete*). | Une promo ciblée ne s'applique qu'aux produits concernés. |

---

### Phase 2 — Gestion opérationnelle complète (Semaine 3–4)

| Tâche | Description détaillée | Livrable / Critère de validation |
|---|---|---|
| **2.1 Machine à états des commandes** | Valider strictement les transitions du cycle de vie (`nouvelle` → `confirmee` → `en_attente_production` → `en_preparation` → `prete` → `en_livraison_ou_retrait` → `livree_ou_retiree` → `terminee`, + `annulee`/`refusee`) et historiser chaque changement dans `audit_logs`. | Transitions invalides rejetées (HTTP 400). |
| **2.2 Production & Déstockage** | Calcul automatique des besoins en ingrédients pour les commandes du jour/semaine (`GET /api/recipes/production-needs`). Déstockage optionnel automatique lors du passage en `en_preparation` ou `terminee`. | Le responsable de production voit la liste exacte des ingrédients à préparer. |
| **2.3 Fournisseurs & Achats** | Ajouter les modèles et routes `suppliers` et `purchases` (liés aux entrées de stock `stock_movements` et aux dépenses `expenses`). | Un achat d'ingrédient met à jour le stock, le coût unitaire moyen pondéré (CUMP) et la dépense. |
| **2.4 Zones de livraison & Livreurs** | Ajouter `delivery_zones` (tarification par zone) et `couriers` (livreurs) ; calcul automatique des frais de livraison lors de la commande. | Tarification automatique selon la zone choisie par le client. |
| **2.5 Fidélité, Favoris & Avis** | Ajouter `favorites`, `reviews` (avec modération admin) et règles de points/récompenses fidélité après N commandes terminées. | Le client consulte ses favoris, laisse un avis modérable et cumule des récompenses. |
| **2.6 Paramètres de l'atelier** | Table `shop_settings` (horaires, délais min. de commande, créneaux disponibles, moyens de paiement actifs, textes du site vitrine). | Configuration modifiable depuis le back-office sans redéploiement. |

---

### Phase 3 — Reporting, Sécurité & Mise en production (Semaine 5)

| Tâche | Description détaillée | Livrable / Critère de validation |
|---|---|---|
| **3.1 Reporting & Exports** | Endpoints `/api/analytics/sales`, `/api/analytics/products`, `/api/analytics/profitability` avec filtres (période, produit, catégorie, canal, statut) + export CSV/Excel (`openpyxl`). | Distinction claire CA, encaissements, dépenses, coûts matières et marges estimées. |
| **3.2 Sécurité & Observabilité** | Headers de sécurité, validation stricte CORS, logs structurés JSON, endpoint `/health` vérifiant la connexion PostgreSQL, journal d'audit consultable par l'admin (`GET /api/audit-logs`). | Aucune fuite de stacktrace en production ; actions sensibles tracées. |
| **3.3 Déploiement & Reverse Proxy** | Configuration `deployment/reverse-proxy/Caddyfile` (HTTPS automatique Let's Encrypt), `docker-compose.prod.yml` (redémarrage auto, limites mémoire adaptées à un petit VPS). | API accessible en HTTPS avec renouvellement automatique de certificat. |
| **3.4 Sauvegardes PostgreSQL** | Script cron quotidien `pg_dump` compressé, rotation sur 14 jours, synchronisation hors VPS (`rclone` vers stockage externe) + test documenté de restauration. | Restauration vérifiée sur une base vierge (critère de recette). |

---

### Phase 4 — Module Data Science & Machine Learning (Semaine 6+)

Déclenchée dès que l'historique réel de commandes est suffisant :

| Module | Approche technique (`analytics/`) | Intégration Backend |
|---|---|---|
| **4.1 Segmentation RFM** | Script Pandas calculant Récence, Fréquence, Montant par client → segments (`Champions`, `Fidèles`, `À potentiel`, `À risque`, `Inactifs`). | Table `customer_segments` + `GET /api/analytics/segments`. |
| **4.2 Prévision des ventes** | Modèles séries temporelles (moyennes mobiles / régression saisonnière / Scikit-learn) par produit et par jour/semaine. | Table `sales_forecasts` + `GET /api/analytics/forecasts/sales`. |
| **4.3 Prévision matières premières** | Croisement `sales_forecasts` × `recipes` pour anticiper les achats d'ingrédients. | `GET /api/analytics/forecasts/ingredients`. |
| **4.4 Recommandations produits** | Règles d'association (*market basket analysis*) sur `order_items` (ex. gâteau → cupcakes/coffrets). | `GET /api/products/{id}/recommendations`. |
| **4.5 Évaluation des promotions** | Comparaison CA, volume et marge nette avec/sans promotion. | `GET /api/analytics/promotions`. |

---

## 5. Matrice des endpoints REST et permissions (RBAC)

| Domaine | Préfixe | Public | Client | Commercial | Production | Stocks/Fin. | Admin |
|---|---|---|---|---|---|---|---|
| Authentification | `/api/auth` | Login / Register | Me | Me | Me | Me | Me |
| Personnel & Rôles | `/api/users` | — | — | — | — | — | CRUD |
| Clients | `/api/customers` | — | Profil & Adresses | CRUD | — | — | CRUD |
| Catalogue | `/api/categories`, `/api/products` | Lecture | Lecture | Lecture | Lecture | Lecture | CRUD |
| Recettes & Ingrédients | `/api/recipes` | — | — | — | Lecture/Écriture | Lecture/Ingr. | CRUD |
| Commandes | `/api/orders` | — | Créer (web) & Mes cmd | CRUD multicanal | Lecture & Statut | Lecture | CRUD |
| Paiements | `/api/payments` | — | Mes paiements | Enregistrer/Lire | — | Enregistrer/Lire | CRUD |
| Promotions | `/api/promotions` | Actives | Actives | Lecture | — | — | CRUD |
| Stocks | `/api/inventory` | — | — | — | Alertes/Sorties | CRUD | CRUD |
| Livraisons | `/api/deliveries` | — | Suivi | CRUD | Lecture | — | CRUD |
| Dépenses | `/api/expenses` | — | — | — | — | CRUD | CRUD |
| Statistiques | `/api/analytics` | — | — | Dashboard | — | Dashboard/Marges | Complet |
| Notifications | `/api/notifications` | — | Mes notifs | Créer | — | — | CRUD |

---

## 6. Stratégie de tests et recette

1. **Tests unitaires (`pytest`)** : calculs de coûts/marges, application/rejet des promotions, transitions de statuts, calcul des soldes clients.
2. **Tests d'intégration API** : exécutés sur **PostgreSQL** (via conteneur Docker en CI) pour valider les migrations Alembic, contraintes d'unicité, transactions concurrentes et performances SQL.
3. **Tests de sécurité** : vérification systématique des codes `401` / `403` pour chaque rôle, validation des entrées malformées (`422`), protection contre les accès croisés entre clients (IDOR).
4. **Checklist de recette (Cahier des charges §11)** :
   - [x] Catalogue consultable sans authentification.
   - [x] Inscription client et passage de commande web personnalisée (retrait ou livraison).
   - [x] Saisie manuelle d'une commande téléphone/WhatsApp par un vendeur dans le même back-office.
   - [x] Enregistrement d'un acompte et calcul exact du solde restant.
   - [x] Promotion active appliquée et promotion expirée refusée.
   - [x] Suivi des commandes par la production et mise à jour/alertes de stocks.
   - [x] Isolation stricte des permissions par rôle.
   - [x] Cohérence des statistiques du tableau de bord.
   - [ ] Test complet de sauvegarde et restauration PostgreSQL sur l'environnement cible.

---

## 7. Budget et exploitation cible (VPS)

| Poste | Solution retenue | Coût mensuel estimatif |
|---|---|---|
| Serveur VPS (2 vCPU, 2–4 Go RAM) | Linux + Docker Compose (PostgreSQL + FastAPI + Caddy) | 4 000 – 8 000 FCFA |
| Nom de domaine | Renouvellement annuel lissé | 500 – 1 000 FCFA |
| Sauvegardes externes | Stockage objet compatible S3 / Backblaze B2 | 1 000 – 2 000 FCFA |
| Réserve imprévus | Monitoring / trafic | 1 000 – 3 000 FCFA |
| **Total estimatif** | **Dans la cible 10 000 – 20 000 FCFA/mois** | **6 500 – 14 000 FCFA** |

