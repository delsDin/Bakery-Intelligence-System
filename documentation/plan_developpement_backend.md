# Plan de développement complet du Backend : Bakery Intelligence System

**Projet :** Plateforme de gestion et de vente de produits pâtissiers  
**Stack :** Python 3.12+, FastAPI, SQLAlchemy 2.0, Alembic, PostgreSQL 16, Pillow, Docker Compose  
**Budget d'exploitation cible :** 10 000 à 20 000 FCFA/mois (VPS Linux)

## 1. Objectifs et principes d'architecture

Le backend expose une **API REST** unique consommée par :
1. **L'espace public et client (PWA React.js)** : catalogue, personnalisation, panier, commandes, suivi, profil, galerie et notifications.
2. **Le back-office personnel (3 à 5 comptes)** : gestion multicanale des commandes (web, atelier, WhatsApp, téléphone, SMS), recettes, stocks, paiements, livraisons, promotions, médias, dépenses et tableau de bord.
3. **Le module Data Science / ML (Phase 4)** : scripts Python périodiques (Pandas, NumPy, Scikit-learn) alimentant des endpoints analytiques.

### Principes directeurs
* **Intégrité financière et historique** : montants en `NUMERIC(12, 2)`, historisation des prix, coûts de fabrication et options dans `order_items` au moment de la commande.
* **Séparation des responsabilités** : `routers` (HTTP), `services` (logique métier et transactions), `models` (persistance SQLAlchemy), `schemas` (validation Pydantic v2).
* **Sécurité par défaut** : JWT, hachage `bcrypt`, contrôle d'accès par rôles cumulables (`admin`, `commercial`, `production`, `stocks_finances`), journalisation (`audit_logs`) et limitation de débit (*rate limiting*).

## 2. Arborescence cible du backend

```text
backend/
  app/
    api/
      deps.py                  # Session DB, auth JWT staff/client, require_roles()
      routers/                 # Endpoints REST par domaine (/api/*)
    core/
      config.py                # Settings Pydantic (.env), garde-fou prod, config média
      database.py              # Engine SQLAlchemy, SessionLocal, get_db
      rate_limit.py            # Limitation des tentatives de connexion
      security.py              # bcrypt et PyJWT
      logging.py               # Logs structurés JSON avec métadonnées de requête
    models/                    # Modèles SQLAlchemy 2.0 (13 domaines)
    schemas/                   # Schémas Pydantic v2 (Create, Update, Out)
    services/                  # Logique métier réutilisable et transactions atomiques
      order_service.py         # Calculs, promos ciblées, machine à états
      payment_service.py       # Acomptes, soldes, validation paiements, anti-surpaiement
      inventory_service.py     # Mouvements avec verrous, alertes, besoins production
      media_service.py         # Validation MIME/taille, redimensionnement et compression WebP
      procurement_service.py   # Achats fournisseurs, CUMP, mouvements stock et dépenses
      export_service.py        # Exports tabulaires CSV et Excel (openpyxl)
      ml_service.py            # Segmentation RFM, prévisions, recommandations et promos
    seed.py                    # Rôles par défaut et compte administrateur initial
    main.py                    # Point d'entrée FastAPI, CORS, sécurité HTTP, médias, /health
  migrations/                  # Migrations Alembic versionnées
  tests/                       # Suite Pytest (18 tests automatisés actifs)
  alembic.ini
  pyproject.toml
  Dockerfile
  .env.example
```

## 3. Synthèse globale de l'avancement

* **Socle initial MVP** : 100 % terminé.
* **Phase 1 (Fondations et MVP)** : **100 %** (5 tâches sur 5 terminées à 100 %).
* **Phase 2 (Gestion opérationnelle complète)** : **100 %** (6 tâches sur 6 terminées à 100 %).
* **Phase 3 (Reporting, Sécurité et Production)** : **100 %** (4 tâches sur 4 terminées à 100 %).
* **Phase 4 (Data Science et ML)** : **100 %** (5 tâches sur 5 terminées à 100 %).

## 4. Plan de développement détaillé par phases

### Phase 1 : Consolidation des fondations et MVP (Semaines 1 et 2)

* [x] **1.1 Migrations Alembic (100 %)** : Contraintes SQL `CHECK` et index composites (`orders(status, created_at)`, `orders(customer_id, created_at)`) ajoutés aux modèles ; migration initiale (`a2032dece385_initial_schema_with_constraints.py`) générée et vérifiée en `upgrade head` et `downgrade base`.
* [x] **1.2 Couche Services (100 %)** : Logique métier extraite dans `order_service.py`, `payment_service.py`, `inventory_service.py` et `media_service.py` avec verrous transactionnels `with_for_update()` sur les stocks, paiements et promotions.
* [x] **1.3 Auth complète (100 %)** : JWT staff et client, hachage `bcrypt`, rôles cumulables, limitation des tentatives de connexion (`429 Too Many Requests`), refresh token avec rotation et isolation de type, changement de mot de passe et réinitialisation par jeton temporaire signé.
* [x] **1.4 Upload d'images (100 %)** : Endpoints `/api/media/upload`, `/api/media/products/{id}/image`, `/api/media/gallery` et `DELETE /api/media/{folder}/{filename}` avec validation MIME/taille, décodage réel Pillow, redimensionnement proportionnel, compression WebP, stockage local monté en volume Docker (`media_data`), journal d'audit et tests automatisés.
* [x] **1.5 Catalogue et Promotions avancés (100 %)** : Ciblage produit (`promotion_products`) appliqué dans le calcul de commande, validation pourcentage inférieur ou égal à 100 %, `PATCH /api/promotions/{id}`, statistiques de campagne (`GET /api/promotions/{id}/stats`) et désactivation logique.

### Phase 2 : Gestion opérationnelle complète (Semaines 3 et 4)

* [x] **2.1 Machine à états des commandes (100 %)** : Validation stricte des transitions (`ALLOWED_STATUS_TRANSITIONS`) avec rejet HTTP 400 des transitions interdites et journalisation systématique dans `audit_logs`.
* [x] **2.2 Production et Déstockage (100 %)** : Lecture détaillée des recettes (`GET /api/recipes/product/{id}`), calcul des besoins matières premières (`GET /api/recipes/production-needs`) et déstockage automatique optionnel (`auto_deduct_stock=True`) lors du passage en `en_preparation`.
* [x] **2.3 Fournisseurs et Achats (100 %)** : Modèles et routes `/api/suppliers` et `/api/purchases` liés atomiquement aux entrées de stock, au recalcul du coût unitaire moyen pondéré (CUMP), aux dépenses (`matieres_premieres`) et aux journaux d'audit.
* [x] **2.4 Zones de livraison et Livreurs (100 %)** : Tables `delivery_zones` et `couriers`, tarification automatique par `zone_id` dans les commandes, endpoints `/api/deliveries/zones` et `/api/deliveries/couriers` et affectation d'un livreur via `courier_id`.
* [x] **2.5 Fidélité, Favoris et Avis (100 %)** : Tables `customer_favorites`, `product_reviews` (modération administrateur) et `loyalty_rewards`, endpoints `/api/engagement/*` avec déblocage automatique des récompenses selon le seuil configuré.
* [x] **2.6 Paramètres de l'atelier (100 %)** : Table singleton `shop_settings` et endpoints `/api/settings/public`, `/api/settings` (lecture et mise à jour administrateur journalisée).

### Phase 3 : Reporting, Sécurité et Mise en production (Semaine 5)

* [x] **3.1 Reporting et Exports (100 %)** : Tableau de bord enrichi (`/api/analytics/dashboard`) avec filtres multi-critères, rentabilité par produit, évolution journalière et exports téléchargeables CSV et Excel (`openpyxl`) sur `/api/analytics/exports/orders`, `/profitability` et `/expenses`.
* [x] **3.2 Sécurité et Observabilité (100 %)** : Garde-fou `SECRET_KEY` en production, CORS configuré, en-têtes de sécurité HTTP (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Strict-Transport-Security` en production), corrélation `X-Request-ID`, logs structurés JSON, `/health` avec contrôle DB et consultation admin `/api/audit-logs`.
* [x] **3.3 Déploiement et Reverse Proxy (100 %)** : `Dockerfile`, `deployment/docker-compose.yml`, `deployment/docker-compose.prod.yml` (migrations Alembic au démarrage, limites mémoire VPS) et `deployment/reverse-proxy/Caddyfile` (HTTPS automatique Let's Encrypt).
* [x] **3.4 Sauvegardes PostgreSQL (100 %)** : Scripts `deployment/scripts/backup_postgres.sh` (dump compressé, rotation 14 jours, synchronisation externe `rclone`) et `deployment/scripts/restore_postgres.sh` validés syntaxiquement.

### Phase 4 : Module Data Science et Machine Learning (Semaine 6 et suivantes)

* [x] **4.1 Segmentation RFM (100 %)** : Calcul des scores Récence, Fréquence et Montant, classification en segments (`Champions`, `Fideles`, `A potentiel`, `A risque`, `Inactifs`), persistance dans `customer_segments` et endpoint `GET /api/analytics/segments`.
* [x] **4.2 Prévision des ventes (100 %)** : Prévision par moyenne pondérée et tendance linéaire amortie par produit sur horizon configurable (1 à 90 jours), indicateur de confiance, persistance dans `sales_forecasts` et endpoint `GET /api/analytics/forecasts/sales`.
* [x] **4.3 Prévision matières premières (100 %)** : Croisement des prévisions de ventes avec les recettes et stocks disponibles pour calculer les quantités à acheter et leur coût estimé via `GET /api/analytics/forecasts/ingredients`.
* [x] **4.4 Recommandations produits (100 %)** : Analyse de co-occurrence de panier (support, confiance, lift) excluant les produits indisponibles via l'endpoint public `GET /api/products/{id}/recommendations`.
* [x] **4.5 Évaluation avancée des promotions (100 %)** : Comparaison CA, remises accordées, marge brute estimée et écart de panier moyen par rapport aux commandes hors promotion via `GET /api/analytics/promotions`, plus script périodique `analytics/run_analytics.py`.

## 5. Matrice des endpoints REST et permissions (RBAC)

* **Authentification (`/api/auth`)** : Public (login, register), Client/Staff (profil `me`).
* **Personnel et Rôles (`/api/users`)** : Administrateur uniquement (CRUD).
* **Clients (`/api/customers`)** : Client (profil `me`, adresses `me/addresses`), Commercial et Admin (CRUD et fiche enrichie).
* **Catalogue (`/api/categories`, `/api/products`)** : Public et tous rôles en lecture, Administrateur en écriture.
* **Médias et Galerie (`/api/media`)** : Public en lecture sur `/gallery` et `/media/*`, Administrateur pour upload et suppression.
* **Recettes et Ingrédients (`/api/recipes`)** : Production, Stocks/Finances et Admin en lecture et besoins production, Production/Admin pour recettes, Stocks/Finances/Admin pour ingrédients.
* **Commandes (`/api/orders`)** : Client (création web, liste et détail `mine`), Commercial/Admin (CRUD multicanal), Production (lecture et transitions de statut), Stocks/Finances (lecture).
* **Paiements (`/api/payments`)** : Client (`customer/mine`), Commercial, Stocks/Finances et Admin (enregistrement, validation `PATCH` et lecture).
* **Promotions (`/api/promotions`)** : Public (offres actives), Commercial/Stocks/Finances (stats), Administrateur (CRUD).
* **Stocks (`/api/inventory`)** : Production (alertes et mouvements), Stocks/Finances et Admin (CRUD).
* **Livraisons (`/api/deliveries`)** : Public en lecture sur `/zones`, Production en lecture, Commercial et Admin en gestion (livraisons et livreurs), Admin sur `/zones`.
* **Fournisseurs et Achats (`/api/suppliers`, `/api/purchases`)** : Stocks/Finances et Admin (CRUD et achats avec CUMP).
* **Fidélité, Favoris et Avis (`/api/engagement`)** : Public (avis approuvés), Client (favoris, soumission d'avis, fidélité `loyalty/me`), Admin (modération des avis).
* **Paramètres atelier (`/api/settings`)** : Public sur `/public`, Admin en lecture et modification.
* **Dépenses (`/api/expenses`)** : Stocks/Finances et Admin (CRUD avec filtres de dates).
* **Statistiques (`/api/analytics`)** : Commercial, Stocks/Finances et Admin (dashboard filtré et rentabilité).
* **Notifications (`/api/notifications`)** : Client (`customer/mine`), Commercial et Admin (création).
* **Journal d'audit (`/api/audit-logs`)** : Administrateur uniquement (lecture filtrée et paginée).

## 6. Checklist de recette (Cahier des charges section 11)

* [x] Catalogue consultable sans authentification.
* [x] Inscription client et passage de commande web personnalisée (retrait ou livraison).
* [x] Saisie manuelle d'une commande téléphone ou WhatsApp par un vendeur dans le même back-office.
* [x] Enregistrement d'un acompte et calcul exact du solde restant.
* [x] Promotion active (et ciblée) appliquée, promotion expirée ou non éligible refusée.
* [x] Suivi des commandes par la production, lecture des recettes et calcul des besoins en ingrédients.
* [x] Mise à jour des stocks et détection des alertes de seuil.
* [x] Isolation stricte des permissions par rôle.
* [x] Cohérence des statistiques du tableau de bord et des filtres.
* [x] Upload, redimensionnement et compression WebP des images produits et galerie.
* [ ] Test complet de sauvegarde et restauration PostgreSQL sur l'environnement cible.

## 7. Budget et exploitation cible (VPS)

* **Serveur VPS (2 vCPU, 2 à 4 Go RAM)** : Linux avec Docker Compose (PostgreSQL, FastAPI, Caddy) : 4 000 à 8 000 FCFA/mois.
* **Nom de domaine** : renouvellement annuel lissé : 500 à 1 000 FCFA/mois.
* **Sauvegardes externes** : stockage objet compatible S3 ou Backblaze B2 : 1 000 à 2 000 FCFA/mois.
* **Réserve imprévus** : monitoring et trafic : 1 000 à 3 000 FCFA/mois.
* **Total estimatif** : 6 500 à 14 000 FCFA/mois (dans la cible de 10 000 à 20 000 FCFA/mois).
