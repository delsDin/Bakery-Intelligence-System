# Audit de conformité fonctionnelle et sécurité du Backend

**Périmètre analysé :** API FastAPI, modèles SQLAlchemy, migrations Alembic, services métier, modules analytiques, suite de tests Pytest (18 tests validés) et configuration de déploiement Docker/Caddy.  
**Référentiels :** Cahier des charges fonctionnel et technique (Version 1.0) et inventaire fonctionnel de la plateforme.

## 1. Synthèse exécutive

Le backend répond globalement aux besoins fonctionnels du cahier des charges : les 18 domaines REST attendus sont implémentés, les règles métier majeures sont isolées dans la couche `services/`, la base de données dispose de migrations Alembic versionnées avec contraintes `CHECK`, et les 18 tests automatisés passent.

Cependant, une analyse approfondie en vue d'une mise en production réelle met en évidence **des points d'amélioration critiques en sécurité** (gestion de l'IP derrière reverse proxy, invalidation des jetons JWT après changement de mot de passe, usage unique des jetons de réinitialisation) ainsi que **quelques écarts fonctionnels et d'exploitation** (normalisation des numéros de téléphone, contrôle du délai minimum de préparation, validation sur PostgreSQL 16).

## 2. Conformité fonctionnelle

### 2.1 Exigences pleinement couvertes

* **Utilisateurs et rôles cumulables** : gestion des comptes personnel (`admin`, `commercial`, `production`, `stocks_finances`), attribution multiple de rôles via `user_roles` et contrôle RBAC systématique.
* **Catalogue et recettes** : catégories, produits, options de personnalisation, upload et compression WebP des images, recettes liées aux ingrédients, calcul du coût de fabrication (matières et emballage) et de la marge brute estimée.
* **Commandes multicanales** : centralisation des canaux (`web`, `atelier`, `whatsapp`, `phone`, `sms`), historisation des prix et coûts dans `order_items`, machine à états stricte sur les 10 statuts, déstockage automatique optionnel au passage en préparation.
* **Paiements et finances** : encaissements espèces et Mobile Money, gestion des acomptes et soldes, validation/rejet des paiements en attente, garde-fou anti-surpaiement, suivi des dépenses.
* **Promotions** : réductions fixes ou en pourcentage (plafonnées à 100 %), dates de validité, limite d'utilisation verrouillée transactionnellement, ciblage par produit (`promotion_products`) et statistiques par campagne.
* **Approvisionnement, stocks et livraisons** : fournisseurs, achats avec recalcul automatique du CUMP et génération de dépense, mouvements de stock verrouillés, alertes de seuil, besoins production, zones de livraison tarifées et livreurs.
* **Engagement client et paramètres** : favoris, avis clients avec modération administrateur, programme de fidélité à paliers, paramètres globaux de l'atelier modifiables à chaud.
* **Reporting, exports et Data Science** : tableau de bord filtrable, exports CSV et Excel (`openpyxl`), segmentation RFM, prévisions des ventes et des matières premières, recommandations produits par co-occurrence et évaluation comparative des promotions.

### 2.2 Écarts fonctionnels à corriger ou ajouter

* **Contrôle du délai minimum de préparation non appliqué** : chaque produit possède `min_prep_hours` et l'atelier possède `min_order_hours`, mais la création de commande ne vérifie pas que `requested_datetime` respecte ce délai minimum.
* **Normalisation des numéros de téléphone absente** : la déduplication des fiches clients repose sur `customers.phone`, mais `+229 97 00 00 01` et `+22997000001` sont actuellement traités comme deux chaînes distinctes, ce qui peut créer des doublons.
* **Vérification des moyens de paiement actifs** : `shop_settings` expose `accept_cash` et `accept_mobile_money`, mais l'enregistrement d'un paiement ne vérifie pas encore ces drapeaux.
* **Écriture en base sur des requêtes HTTP GET** : `GET /api/analytics/segments` et `GET /api/analytics/forecasts/sales` persistent des données (`persist=True`) lors d'une requête `GET`. Selon les standards REST, les requêtes `GET` doivent rester en lecture seule et le rafraîchissement doit passer par un endpoint `POST` dédié ou par le script batch périodique.
* **Gestion des créneaux et calendrier des commandes** : aucun endpoint dédié ne regroupe les commandes par jour/créneau ni ne plafonne la capacité de production journalière de l'atelier.
* **Nettoyage des anciennes images produits** : le remplacement de la photo d'un produit via `POST /api/media/products/{product_id}/image` ne supprime pas l'ancien fichier WebP sur disque, ce qui peut consommer de l'espace sur un petit VPS à long terme.
* **Historique d'audit incomplet sur le catalogue** : les créations et modifications de prix produits (`POST/PATCH /api/products`) ne sont pas encore journalisées dans `audit_logs`.

## 3. Audit de sécurité

### 3.1 Points critiques (Priorité haute avant mise en production)

* **Limitation de tentatives inefficace derrière Caddy et multi-workers** :
  * Le limiteur de connexion en mémoire utilise `request.client.host`. Derrière le reverse proxy Caddy, toutes les requêtes proviennent de l'IP interne du conteneur Caddy : un attaquant bloquerait tous les utilisateurs, ou le compteur serait partagé à tort. Il faut activer les en-têtes proxy sur Uvicorn (en n'acceptant `X-Forwarded-For` que depuis le réseau interne Docker).
  * Avec `uvicorn` configuré sur 2 workers, chaque worker maintient son propre dictionnaire en mémoire, ce qui double le seuil effectif et perd l'état au redémarrage. Une persistance légère (table PostgreSQL dédiée ou Redis) est recommandée.
* **Non-invalidation des jetons JWT après changement ou réinitialisation de mot de passe** :
  * Lorsqu'un utilisateur change ou réinitialise son mot de passe, les anciens `access_token` et `refresh_token` déjà émis restent valides jusqu'à leur expiration (jusqu'à 7 jours pour un refresh token).
  * **Correction recommandée** : ajouter un entier `token_version` (ou un horodatage `password_changed_at`) sur `users` et `customers`, l'inclure dans les claims JWT, l'incrémenter à chaque changement/réinitialisation de mot de passe et le vérifier dans la dépendance d'authentification et sur `/api/auth/refresh`.
* **Jeton de réinitialisation de mot de passe réutilisable** :
  * Un jeton `password_reset` reste valide pendant 30 minutes et peut être soumis plusieurs fois tant qu'il n'est pas expiré.
  * **Correction recommandée** : invalider le jeton dès son premier usage via `token_version` ou une table de jetons consommés (`used_reset_tokens` / `jti`).

### 3.2 Points importants (Priorité moyenne)

* **Absence de limitation de débit sur l'inscription et la demande de réinitialisation** :
  * `POST /api/auth/customer/register` et `POST /api/auth/password-reset/request` ne sont pas soumis au rate limiting, ce qui expose à la création massive de comptes ou à l'énumération de numéros de téléphone via le code `409 Conflict` sur l'inscription.
* **Politique de complexité des mots de passe minimale** :
  * Seule une longueur minimale de 6 caractères est exigée. Il est recommandé de passer à 8 caractères minimum (avec au moins une lettre et un chiffre) pour les comptes personnel.
* **Expiration longue des jetons d'accès** :
  * `ACCESS_TOKEN_EXPIRE_MINUTES` est fixé à 480 minutes (8 heures) alors qu'un mécanisme de `refresh_token` existe désormais. Ramener la durée de vie de l'access token à 30 ou 60 minutes réduit fortement l'impact d'un vol de jeton.
* **Gestion des sessions actives** :
  * L'inventaire fonctionnel prévoit une page de gestion des sessions actives (`logout` / révocation). Un stockage des refresh tokens actifs (hachés en base avec date d'expiration, appareil/IP et révocation individuelle ou globale) permettrait de fermer une session à distance.

### 3.3 Bonnes pratiques déjà respectées

* Hachage des mots de passe par `bcrypt` avec sel aléatoire.
* Isolation stricte des types de jetons JWT (`access`, `refresh`, `password_reset`).
* Garde-fou bloquant le démarrage en production avec la clé `SECRET_KEY` par défaut.
* Requêtes SQL paramétrées via SQLAlchemy 2.0 (protection native contre les injections SQL).
* En-têtes de sécurité HTTP (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Strict-Transport-Security` en production) et désactivation de `/docs` en production.
* Validation stricte des uploads d'images (liste blanche de dossiers, vérification MIME, décodage réel Pillow, conversion WebP, renommage aléatoire).

## 4. Performance, fiabilité et tests

* **Exécution des tests sur PostgreSQL 16** : les 18 tests actuels s'exécutent sur SQLite en mémoire. Il est indispensable d'ajouter une exécution de tests d'intégration sur PostgreSQL 16 (via Docker) afin de valider les verrous `SELECT ... FOR UPDATE`, les contraintes `CHECK` natives, les migrations Alembic et le cycle complet `backup_postgres.sh` suivi de `restore_postgres.sh`.
* **Agrégations en mémoire dans le reporting et le ML** : les requêtes analytiques chargent actuellement les objets `Order` complets en mémoire Python. Pour garantir la stabilité sous la limite de 512 Mo de RAM du VPS après plusieurs années d'activité, il faudra migrer les agrégations principales vers des requêtes SQL (`GROUP BY`, `SUM`, fenêtres temporelles bornées).
* **Pagination manquante sur quelques endpoints** : `GET /api/promotions`, `GET /api/recipes/ingredients` et `GET /api/deliveries/zones` ne sont pas encore paginés.
* **Gestionnaire global d'exceptions** : ajouter un handler global en production garantissant qu'aucune trace interne n'est exposée en cas d'erreur 500 tout en journalisant la stacktrace en JSON avec le `request_id`.

## 5. Suivi du plan d'action avant mise en production

* [x] **Sécurité critique** : `token_version` ajouté sur `users` et `customers` (migration Alembic `c669da2a9149_security_hardening_token_version.py`), invalidation immédiate des JWT au changement/reset de mot de passe et sur `logout-all`, jeton de réinitialisation strictement à usage unique, `ACCESS_TOKEN_EXPIRE_MINUTES` ramené à 60 minutes, lecture de `X-Forwarded-For` et en-têtes proxy activés sur Uvicorn derrière Caddy.
* [x] **Durcissement Auth** : rate limiting étendu à `/customer/register` et `/password-reset/request`, longueur minimale des mots de passe portée à 8 caractères et normalisation canonique des numéros de téléphone.
* [x] **Cohérence métier et REST** : validation de `min_prep_hours` et `min_order_hours` sur `requested_datetime`, contrôle de `accept_cash` et `accept_mobile_money` sur les paiements, `GET` analytiques passés en lecture seule avec endpoints `POST .../refresh`, journalisation des créations/modifications de prix produits, suppression de l'ancienne image WebP lors d'un remplacement et gestionnaire global d'erreurs 500.
* [ ] **Validation infrastructure cible** : exécuter la suite `pytest` (21 tests) et un test réel de sauvegarde/restauration sur un conteneur PostgreSQL 16 (à réaliser lors du déploiement sur le VPS ou via Docker local).
* [ ] **Améliorations futures optionnelles** : rate limiting partagé en base pour le multi-workers, agrégations analytiques 100 % SQL pour très gros volumes et calendrier de capacité journalière.

