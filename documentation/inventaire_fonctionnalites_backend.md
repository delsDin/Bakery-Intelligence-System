# Inventaire complet des fonctionnalités actuelles du Backend (regroupé par module)

**Application :** Bakery Intelligence System API (moteur modulaire FastAPI, SQLAlchemy 2.0, PostgreSQL 16, Alembic)  
**Volume actuel :** 14 modules métier autonomes (`backend/app/modules/`), 152 opérations REST réparties sur 129 chemins, 1 endpoint WebSocket temps réel, 40 tables relationnelles, 14 migrations Alembic, documentation OpenAPI exportée (`documentation/openapi.json`), politique de conservation automatisée et 79 tests automatisés (0 avertissement, 0 erreur Pyright).

## Partie 1. Modules socles obligatoires (`required=True`)

### 1. Module `core_auth` : Authentification, Personnel, Audit, Paramètres et Modules

* **Authentification et sessions (`/api/auth`)** :
  * `POST /api/auth/staff/login` : connexion personnel par email et mot de passe (`bcrypt`), émission d'un `access_token` (60 min) et d'un `refresh_token` (7 jours) liés à `token_version`, sous contrôle de rate limiting par IP réelle (`X-Forwarded-For`).
  * `GET /api/auth/staff/me` : consultation du profil du membre du personnel connecté.
  * `POST /api/auth/staff/change-password` : modification du mot de passe personnel (8 caractères min.) avec incrémentation de `token_version` (invalidation immédiate de toutes les sessions antérieures) et journalisation dans `audit_logs`.
  * `POST /api/auth/staff/logout-all` : révocation immédiate de toutes les sessions actives du membre du personnel.
  * `POST /api/auth/customer/register` : inscription client avec normalisation automatique du numéro de téléphone, rapprochement d'une fiche créée en boutique/WhatsApp/invité, mot de passe 8 caractères min. et rate limiting.
  * `POST /api/auth/customer/login` : connexion client par numéro de téléphone normalisé et mot de passe sous contrôle de rate limiting.
  * `GET /api/auth/customer/me` : consultation du profil du client connecté.
  * `POST /api/auth/customer/change-password` : changement de mot de passe client avec invalidation de toutes les sessions antérieures.
  * `POST /api/auth/customer/logout-all` : révocation immédiate de toutes les sessions actives du client.
  * `POST /api/auth/refresh` : renouvellement et rotation des jetons `access` et `refresh` après vérification du type de jeton et de `token_version`.
  * `POST /api/auth/password-reset/request` : génération d'un jeton temporaire signé (30 min) lié à `token_version`, sous rate limiting, sans divulgation du jeton en production.
  * `POST /api/auth/password-reset/confirm` : réinitialisation du mot de passe avec jeton strictement à usage unique et révocation des anciennes sessions.
* **Personnel, rôles et permissions (`/api/users`)** :
  * `GET /api/users/roles` : liste des 5 rôles cumulables seedés (`admin`, `commercial`, `production`, `stocks_finances`, `livreur`).
  * `GET /api/users/permissions` : catalogue des permissions granulaires déclarées par chaque module métier, filtrable par `?module=` (`admin`).
  * `GET /api/users` : liste de tous les comptes personnel (`admin`).
  * `POST /api/users` : création d'un compte personnel avec attribution de un ou plusieurs rôles cumulables et journalisation d'audit.
  * `PATCH /api/users/{user_id}` : mise à jour du nom, téléphone, statut actif et rôles d'un compte personnel avec protection anti auto verrouillage administrateur.
* **Journal d'audit et politique de conservation (`/api/audit-logs`)** :
  * `GET /api/audit-logs` : consultation paginée et filtrable du journal d'audit des opérations sensibles (`admin`).
  * `POST /api/audit-logs/retention/run` : simulation (`dry_run=true`) ou exécution réelle de la politique de conservation anti accumulation des données (événements comportementaux, notifications, prévisions anciennes, sessions assistant expirées, preuves photo et archivage JSONL optionnel des logs d'audit).
* **Paramètres globaux de l'atelier (`/api/settings`)** :
  * `GET /api/settings/public` : lecture publique des informations de l'atelier (nom, contact, horaires, créneaux, délai minimum, moyens de paiement acceptés, règles de fidélité, texte de présentation).
  * `GET /api/settings` : lecture des paramètres côté back-office (`admin`).
  * `PATCH /api/settings` : modification à chaud des paramètres de l'atelier avec journalisation d'audit (`admin`).
* **Découverte dynamique des modules (`/api/modules`)** :
  * `GET /api/modules` : carte publique des 14 modules activés/désactivés et des options (`guest_checkout`, `whatsapp_cloud_api`) pour l'adaptation dynamique du frontend.
  * `GET /api/modules/manifest` : manifestes détaillés des 14 modules (dépendances, permissions, tags OpenAPI, statut) pour l'administration.

### 2. Module `customers` : Clients, Adresses et Notifications

* **Dépendances** : `core_auth`.
* **Clients et carnet d'adresses (`/api/customers`)** :
  * `GET /api/customers` : recherche paginée de clients par nom, prénom ou téléphone (`admin`, `commercial`).
  * `POST /api/customers` : création manuelle d'une fiche client avec normalisation et déduplication sur le numéro de téléphone (`409` en cas de doublon).
  * `GET /api/customers/{customer_id}` : fiche client enrichie incluant nombre de commandes valides, total dépensé et date de dernière commande.
  * `PATCH /api/customers/{customer_id}` : mise à jour administrative d'une fiche client (préférences, notes, statut, unicité email `409`).
  * `PATCH /api/customers/me` : mise à jour autonome du profil par le client connecté (unicité email `409`).
  * `GET /api/customers/me/addresses` : liste des adresses enregistrées par le client connecté.
  * `POST /api/customers/me/addresses` : ajout d'une adresse de livraison au carnet du client.
  * `DELETE /api/customers/me/addresses/{address_id}` : suppression d'une adresse du client connecté.
  * `GET /api/customers/me/recommendations` : recommandations produits personnalisées basées sur l'historique d'achats, les favoris et les co-occurrences (avec repli sur les meilleures ventes).
* **Notifications multi-canaux (`/api/notifications`)** :
  * `GET /api/notifications/customer/mine` : liste paginée des notifications du client connecté.
  * `GET /api/notifications` : liste paginée back-office filtrable par canal, statut, client et commande (`customers:notifications:send`).
  * `GET /api/notifications/channels-status` : état d'activation et de configuration des 4 canaux (`in_app`, `email` SMTP/API HTTP, `sms` passerelle HTTP, `whatsapp`).
  * `POST /api/notifications` : création et envoi réel (ou simulé si canal désactivé) via le dispatcher multi-canaux en arrière-plan (`BackgroundTasks`) avec journalisation `external_message_id` et `error_detail`.
  * `POST /api/notifications/{notification_id}/retry` : reprise manuelle d'une notification marquée en échec.
  * Déclenchement automatique sur les événements métier clés : création de commande (avec code PIN livraison), transitions de statut commande, démarrage/confirmation livraison et demande de réinitialisation mot de passe.

### 3. Module `catalog` : Catalogue Produits et Médias WebP

* **Dépendances** : `core_auth`.
* **Catégories, produits et options (`/api/categories`, `/api/products`)** :
  * `GET /api/categories` : liste publique des catégories actives (ou toutes en administration).
  * `POST /api/categories` : création d'une catégorie avec unicité du slug (`admin`).
  * `PATCH /api/categories/{category_id}` : modification ou désactivation d'une catégorie (`admin`).
  * `GET /api/products` : catalogue public paginé filtrable par catégorie, mise en avant (`featured`), nouveauté (`is_new`), disponibilité et recherche textuelle.
  * `GET /api/products/{product_id}` : détail public d'un produit actif et de ses options de personnalisation.
  * `GET /api/products/{product_id}/recommendations` : recommandations publiques de produits complémentaires (co-occurrence avec `confidence` et `lift`, plus repli démarrage à froid).
  * `POST /api/products` : création d'un produit, de ses options et de son coût d'emballage avec validation anti XSS des URL d'images et journalisation d'audit (`admin`).
  * `PATCH /api/products/{product_id}` : mise à jour d'un produit (prix, disponibilité, délai minimum de préparation, statut) avec journalisation des changements de prix (`admin`).
  * `POST /api/products/{product_id}/options` : ajout d'une option de personnalisation (taille, parfum, décoration, supplément tarifaire).
* **Médias, compression WebP et galerie (`/api/media`, `/media/*`)** :
  * `POST /api/media/upload` : téléversement administrateur dans un dossier autorisé (`products`, `gallery`, `promotions`, `proofs`) avec validation MIME, limite de taille (5 Mo), décodage réel Pillow, correction d'orientation EXIF, redimensionnement proportionnel (max 1600 px), conversion WebP et journal d'audit.
  * `POST /api/media/delivery-proof` : téléversement par un `livreur` ou `admin` d'une photo preuve de livraison (compressée en WebP dans `proofs`) avec journal d'audit.
  * `POST /api/media/products/{product_id}/image` : téléversement de la photo d'un produit, mise à jour automatique de `product.image_url` et suppression automatique de l'ancienne image WebP locale.
  * `GET /api/media/gallery` : consultation publique des photos de réalisations de l'atelier.
  * `DELETE /api/media/{folder}/{filename}` : suppression sécurisée d'un média avec validation stricte du nom de fichier et journal d'audit.
  * `GET /media/*` : service statique direct des images WebP compressées avec en-tête `Cache-Control: public, max-age=31536000, immutable`.

### 4. Module `orders` : Commandes Multicanales et Commande Invité

* **Dépendances** : `core_auth`, `customers`, `catalog` (option activable `FEATURE_GUEST_CHECKOUT`).
* **Endpoints (`/api/orders`)** :
  * `POST /api/orders/guest` : création d'une commande sans compte (invité) sous contrôle de rate limiting, avec prise en charge d'un coupon (`promotion_code`) ou d'un lien de promotion (`promotion_link_token`), rattachement CRM par téléphone normalisé et émission d'un jeton de suivi sécurisé (`guest_access_token`).
  * `GET /api/orders/guest/{reference}` : consultation sécurisée de la commande invité grâce à sa référence et son jeton `guest_access_token` (vérification en temps constant).
  * `POST /api/orders/customer` : création d'une commande web par le client connecté avec personnalisation (options et message), contrôle du délai minimum de préparation (`min_prep_hours` et `min_order_hours`), application d'un code promo ou lien promo valide, crédit portefeuille optionnel et tarification automatique par zone de livraison.
  * `GET /api/orders/customer/mine` : historique paginé des commandes du client connecté.
  * `GET /api/orders/customer/mine/{order_id}` : détail d'une commande appartenant au client connecté (protection anti accès croisé).
  * `POST /api/orders` : saisie manuelle d'une commande multicanale (`atelier`, `whatsapp`, `phone`, `sms`, `web`) par le personnel (`admin`, `commercial`) avec historisation complète des prix, coûts et options.
  * `GET /api/orders` : liste paginée de toutes les commandes filtrable par statut, canal et client.
  * `GET /api/orders/{order_id}` : détail complet d'une commande (lignes, paiements, livraison, soldes).
  * `PATCH /api/orders/{order_id}/status` : transition contrôlée par machine à états stricte (10 statuts : `nouvelle`, `confirmee`, `en_attente_production`, `en_preparation`, `prete`, `en_livraison_ou_retrait`, `livree_ou_retiree`, `terminee`, `annulee`, `refusee`), option `auto_deduct_stock`, restitution automatique du portefeuille en cas d'annulation/refus et journalisation d'audit.

## Partie 2. Modules optionnels activables (`required=False`)

### 5. Module `payments` : Paiements, Acomptes et Soldes

* **Dépendances** : `orders`.
* **Endpoints (`/api/payments`)** :
  * `POST /api/payments` : enregistrement d'un paiement espèces ou Mobile Money (avec référence externe), vérification que le moyen de paiement est actif dans `shop_settings`, garde-fou anti surpaiement, recalcul atomique de `paid_amount` et `balance_due` sur la commande, et journalisation d'audit.
  * `PATCH /api/payments/{payment_id}` : validation, rejet ou annulation d'un paiement (`en_attente`, `confirme`, `rejete`, `annule`) avec recalcul automatique du solde (bloqué sur commande annulée ou refusée).
  * `GET /api/payments` : liste paginée des paiements filtrable par commande.
  * `GET /api/payments/customer/mine` : historique paginé des paiements du client connecté.
  * `GET /api/payments/mobile-money/status` : état opérationnel de l'adaptateur Mobile Money (fournisseur, devise, mode `live`/`simule`).
  * `POST /api/payments/mobile-money/initiate` : initiation idempotente d'un paiement Mobile Money (client connecté, invité avec `guest_token` ou personnel) retournant `provider_transaction_id` et `checkout_url`.
  * `POST /api/payments/mobile-money/webhook` : réconciliation atomique et idempotente des callbacks opérateur/agrégateur après vérification HMAC SHA-256 (`X-MobileMoney-Signature`, politique fail closed).

### 6. Module `promotions` : Promotions, Coupons et Liens Partageables

* **Dépendances** : `catalog`, `orders`.
* **Endpoints (`/api/promotions`)** :
  * `GET /api/promotions` : liste publique paginée des promotions actives dans leur période de validité (ou toutes en administration).
  * `GET /api/promotions/link/{token_or_code}` : résolution publique d'un lien de promotion partageable (`share_token` ou `code`), vérification de validité et journalisation optionnelle de la visite comportementale (`promo_link_visit`).
  * `POST /api/promotions/validate` : validation publique d'un coupon (`promotion_code`) ou d'un lien de promotion (`promotion_link_token`) sur un panier estimatif avant commande.
  * `POST /api/promotions` : création d'une offre (pourcentage plafonné à 100 % ou montant fixe, code promo unique, jeton de lien partageable `share_token`, dates valides, montant minimum, limite d'utilisation, ciblage produit) et journalisation d'audit.
  * `PATCH /api/promotions/{promotion_id}` : modification, ciblage ou désactivation d'une promotion.
  * `GET /api/promotions/{promotion_id}/stats` : statistiques d'une campagne (commandes, ventes, remises accordées, marge brute estimée).

### 7. Module `production_inventory` : Recettes, Coûts de Production, Planning et Stocks

* **Dépendances** : `catalog`.
* **Recettes et ingrédients (`/api/recipes`)** :
  * `GET /api/recipes/ingredients` : liste paginée des ingrédients et de leurs stocks/coûts.
  * `POST /api/recipes/ingredients` : création d'un ingrédient avec unité, coût unitaire, stock initial et seuil d'alerte.
  * `PATCH /api/recipes/ingredients/{ingredient_id}` : mise à jour d'un ingrédient (coût, seuil d'alerte, unité, unicité du nom `409`).
  * `POST /api/recipes` : création ou remplacement de la recette d'un produit avec calcul immédiat du coût ingrédients, coût emballage, coût total de fabrication et marge brute estimée.
  * `GET /api/recipes/product/{product_id}` : consultation détaillée de la recette (instructions, rendement, ingrédients et quantités).
  * `GET /api/recipes/product/{product_id}/cost` : consultation de la fiche de coût et de marge brute estimée d'un produit.
  * `GET /api/recipes/production-needs` : calcul en temps réel des besoins totaux en matières premières pour les commandes en cours avec détection des ruptures potentielles.
* **Stocks et mouvements (`/api/inventory`)** :
  * `GET /api/inventory/alerts` : liste des ingrédients dont le stock courant est inférieur ou égal au seuil d'alerte.
  * `GET /api/inventory/movements` : historique paginé des mouvements de stock filtrable par ingrédient.
  * `POST /api/inventory/movements` : enregistrement d'une entrée, sortie, ajustement ou perte (`WASTE`) avec verrouillage transactionnel `with_for_update()`, contrôle de stock suffisant et journalisation d'audit.
* **Planning de fabrication atelier (`/api/production`)** :
  * `GET /api/production/capacities` : liste paginée des capacités journalières configurées (`max_units`, `max_batches`).
  * `PUT /api/production/capacities/{production_date}` : création ou mise à jour de la capacité atelier d'une journée.
  * `GET /api/production/planning/daily-summary` : synthèse journalière de charge, capacité restante, taux d'utilisation et répartition par opérateur.
  * `POST /api/production/planning/generate-from-orders` : génération idempotente des fournées manquantes à partir des commandes confirmées ou en préparation.
  * `GET /api/production/batches` : liste paginée et filtrable des fournées atelier.
  * `POST /api/production/batches` : création d'une fournée avec contrôle de capacité, validation d'opérateur et étapes par défaut ou personnalisées.
  * `GET /api/production/batches/{batch_id}` : détail d'une fournée, étapes ordonnées et taux d'avancement.
  * `PATCH /api/production/batches/{batch_id}` : modification de date, créneau, priorité, affectation ou quantité d'une fournée active.
  * `POST /api/production/batches/{batch_id}/status` : transition de statut (`en_cours`, `terminee` avec quantités produites et pertes, `annulee`).
  * `PATCH /api/production/batches/{batch_id}/steps/{step_id}` : avancement ou réaffectation d'une étape de fabrication avec auto-démarrage de la fournée.

### 8. Module `procurement_finance` : Fournisseurs, Achats CUMP et Dépenses

* **Dépendances** : `production_inventory`.
* **Fournisseurs et achats (`/api/suppliers`, `/api/purchases`)** :
  * `GET /api/suppliers` : liste paginée des fournisseurs.
  * `POST /api/suppliers` : création d'un fournisseur avec unicité du nom.
  * `PATCH /api/suppliers/{supplier_id}` : mise à jour ou désactivation d'un fournisseur (unicité du nom `409`).
  * `GET /api/purchases` : historique paginé des achats filtrable par fournisseur.
  * `POST /api/purchases` : saisie d'un achat d'ingrédients déclenchant atomiquement la hausse des stocks, le recalcul du CUMP, les mouvements de stock d'entrée, la dépense associée (`matieres_premieres`) et le journal d'audit.
* **Dépenses opérationnelles (`/api/expenses`)** :
  * `GET /api/expenses` : liste paginée des dépenses filtrable par catégorie et par plage de dates.
  * `POST /api/expenses` : enregistrement d'une dépense opérationnelle avec journalisation d'audit.

### 9. Module `deliveries` : Livraisons, Portail Livreur et Suivi GPS

* **Dépendances** : `orders`.
* **Endpoints (`/api/deliveries`, `/api/ws/deliveries`)** :
  * `GET /api/deliveries/zones` : consultation publique paginée des zones de livraison actives et de leurs tarifs.
  * `POST /api/deliveries/zones` : création d'une zone tarifée.
  * `PATCH /api/deliveries/zones/{zone_id}` : modification du tarif, délai ou statut d'une zone (unicité du nom `409`).
  * `GET /api/deliveries/couriers` : liste des livreurs enregistrés.
  * `POST /api/deliveries/couriers` : ajout d'un livreur avec liaison optionnelle `user_id` vers un compte `livreur` et unicité du téléphone.
  * `PATCH /api/deliveries/couriers/{courier_id}` : mise à jour d'un livreur (unicité téléphone et `user_id` `409`/`404`).
  * `GET /api/deliveries/courier/mine` : liste des livraisons assignées au livreur connecté sans exposer le code PIN client (`CourierDeliveryOut`).
  * `POST /api/deliveries/{delivery_id}/start` : démarrage de la tournée (`en_cours` et commande `en_livraison_ou_retrait`) avec diffusion WebSocket et audit.
  * `POST /api/deliveries/{delivery_id}/location` : remontée des coordonnées GPS en cours de tournée et diffusion temps réel WebSocket.
  * `POST /api/deliveries/{delivery_id}/confirm` : confirmation de remise au client après vérification temps constant du code PIN à 6 chiffres (protégé par rate limiting) et preuve photo validée.
  * `GET /api/deliveries/order/{order_id}/tracking` : dernière position GPS et statut de livraison pour le client propriétaire, l'invité muni de son `guest_token`, ou le staff.
  * `WS /api/ws/deliveries/{order_id}` : flux WebSocket authentifié par premier message JSON (`{"type": "auth", "token": "..."}`) diffusant en temps réel les positions GPS et statuts.
  * `GET /api/deliveries` : liste paginée des livraisons filtrable par statut.
  * `PATCH /api/deliveries/{delivery_id}` : affectation d'un livreur via `courier_id`, créneau et statut.

### 10. Module `engagement` : Fidélité, Favoris et Avis Clients

* **Dépendances** : `catalog`, `customers`, `orders`.
* **Endpoints (`/api/engagement`)** :
  * `GET /api/engagement/favorites` : liste des produits favoris du client connecté.
  * `POST /api/engagement/favorites/{product_id}` : ajout idempotent d'un produit en favori.
  * `DELETE /api/engagement/favorites/{product_id}` : suppression d'un favori.
  * `POST /api/engagement/reviews` : soumission d'un avis noté de 1 à 5 étoiles par un client connecté (en attente de modération).
  * `GET /api/engagement/products/{product_id}/reviews` : lecture publique des avis approuvés d'un produit.
  * `PATCH /api/engagement/reviews/{review_id}/moderate` : approbation ou masquage d'un avis par l'administrateur.
  * `GET /api/engagement/loyalty/me` : calcul de la progression fidélité du client connecté et déblocage automatique des récompenses selon le palier configuré.

### 11. Module `referrals` : Parrainage et Portefeuille Interne

* **Dépendances** : `customers`, `orders`.
* **Endpoints (`/api/referrals`)** :
  * `GET /api/referrals/me` : code de parrainage unique du client, liste des filleuls et solde portefeuille interne non retirable (`wallet_withdrawable=false`).
  * `GET /api/referrals/wallet/me` : solde interne et grand livre `wallet_transactions` (crédits parrainage, débits sur commandes et remboursements sur annulation).
  * `GET /api/referrals` : supervision back-office de l'ensemble des parrainages.
  * Déclenchement automatique des récompenses configurables (`wallet_credit`, `discount` ou `gift`) lorsque la première commande éligible du filleul atteint `terminee` et est intégralement payée (`balance_due == 0`).

### 12. Module `tracking` : Suivi Comportemental Utilisateur

* **Dépendances** : `catalog`, `customers`.
* **Endpoints (`/api/tracking`)** :
  * `POST /api/tracking/events` : collecte publique ou authentifiée (rate limitée) d'un événement comportemental (`page_view`, `product_view`, `product_dwell`, `click`, `search`, `add_to_cart`, `remove_from_cart`, `promo_link_visit`, `checkout_start`, `order_completed`) avec temps passé (`duration_ms`), profondeur de défilement (`scroll_depth_pct`) et élément cliqué (`element_id`).
  * `POST /api/tracking/events/batch` : ingestion par lot jusqu'à 50 événements comportementaux en une seule requête.
  * `POST /api/tracking/link-session` : rattachement rétroactif des événements anonymes d'une `session_id` au compte client connecté.
  * `DELETE /api/tracking/me` : anonymisation RGPD à la demande de l'historique comportemental du client connecté.
  * `GET /api/tracking/analytics/summary` : synthèse comportementale (volumes, sessions uniques, top produits consultés, top produits regardés longtemps, éléments les plus cliqués, top recherches et entonnoir de conversion).
  * `GET /api/tracking/analytics/customers/{customer_id}` : profil comportemental et centres d'intérêt d'un client.

### 13. Module `analytics_ml` : Tableau de Bord, Exports et Data Science / ML

* **Dépendances** : `orders`.
* **Endpoints (`/api/analytics`)** :
  * `GET /api/analytics/dashboard` : indicateurs clés (CA du jour, CA du mois, CA filtré, commandes en attente, livraisons en attente, encaissements, soldes clients, dépenses, alertes stock, top produits vendus, produits les plus rentables, évolution journalière) filtrables par période, canal, statut, produit et catégorie.
  * `GET /api/analytics/exports/orders` : export téléchargeable CSV (UTF-8 BOM) ou Excel (`.xlsx`) des commandes filtrées.
  * `GET /api/analytics/exports/profitability` : export CSV ou Excel de la rentabilité estimée par produit.
  * `GET /api/analytics/exports/expenses` : export CSV ou Excel des dépenses filtrées.
  * `GET /api/analytics/segments` : segmentation RFM en lecture seule (`Champions`, `Fideles`, `A potentiel`, `A risque`, `Inactifs`) avec détection de migration (`churn_alert`) et filtres `?segment=` et `?churn_only=true`.
  * `POST /api/analytics/segments/refresh` : recalcul et persistance des segments RFM (`admin`).
  * `GET /api/analytics/forecasts/sales` : prévision en lecture seule des ventes (1 à 90 jours) avec moyenne pondérée, tendance amortie, saisonnalité hebdomadaire, exclusion des jours de fermeture atelier, isolation des pics promotionnels (`exclude_promo_spikes`) et métriques `MAE`/`MAPE`.
  * `POST /api/analytics/forecasts/sales/refresh` : recalcul et historisation des prévisions avec dates cibles dans `sales_forecasts` (`admin`).
  * `POST /api/analytics/forecasts/evaluate` : évaluation a posteriori prévu vs réalisé des prévisions échues par rapport aux ventes réelles constatées.
  * `GET /api/analytics/forecasts/accuracy` : rapport de précision réalisée (MAE, MAPE, biais moyen, direction du biais et détail par produit).
  * `GET /api/analytics/forecasts/history` : consultation de l'historique des prévisions persistées, de leurs valeurs réelles évaluées et de leurs erreurs `MAE`/`MAPE`.
  * `GET /api/analytics/forecasts/ingredients` : prévision des besoins en matières premières intégrant le taux de perte historique (`WASTE`) et une marge de sécurité paramétrable.
  * `GET /api/analytics/promotions` : évaluation comparative des campagnes promotionnelles (CA, remises, marge nette, panier moyen et uplift).
  * `GET /api/analytics/data-readiness` : contrôle de maturité des données collectées avant d'entraîner des modèles ML avancés.

### 14. Module `assistants_whatsapp` : Assistants Intelligents et Automatisation WhatsApp

* **Dépendances** : `catalog`, `orders`.
* **Endpoints (`/api/assistant`, `/api/webhooks/whatsapp`)** :
  * `POST /api/assistant/customer` : assistant public et client connecté (rate limité), supportant la commande conversationnelle multi-étapes sans exposition de données internes ou tierces.
  * `POST /api/assistant/staff` : assistant interne réservé au personnel authentifié, cloisonné par rôle RBAC et proposant des actions d'écriture sans mutation immédiate.
  * `GET /api/assistant/staff/actions` : liste des actions proposées en attente de validation pour l'utilisateur connecté.
  * `POST /api/assistant/staff/actions/{action_id}/confirm` : confirmation humaine explicite exécutant l'action proposée avec revérification RBAC anti TOCTOU et journalisation d'audit.
  * `POST /api/assistant/staff/actions/{action_id}/cancel` : annulation d'une action en attente sans modification en base.
  * `GET /api/webhooks/whatsapp` : vérification du défi Meta (`hub.mode=subscribe`, `hub.verify_token`).
  * `POST /api/webhooks/whatsapp` : réception des messages WhatsApp entrants vérifiée par signature HMAC SHA-256 (politique fail closed en production), dispatch sortant asynchrone via `BackgroundTasks` et commande conversationnelle en canal `whatsapp`.

## Partie 3. Socle technique transversal et exploitation

* **Système** : `GET /health` (disponibilité de l'API et connexion PostgreSQL `SELECT 1`).
* **Base de données et migrations** : 37 tables SQLAlchemy 2.0 avec contraintes `CHECK`, toutes les clés étrangères indexées et index composites, gérées par 12 migrations Alembic vérifiées en `upgrade head`, `alembic check` et `downgrade base`.
* **Documentation et contrats** : spécification OpenAPI enrichie exportée vers `documentation/openapi.json` via `backend/scripts/export_openapi.py`, documentation métier `README.md` dans chacun des 14 modules et gabarit préalable `documentation/modules/TEMPLATE_BESOIN_METIER.md`.
* **Sécurité HTTP et observabilité** : en-têtes `X-Request-ID`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Strict-Transport-Security` (prod), désactivation de `/docs` et `/redoc` en production, journalisation JSON structurée et gestionnaire global 500.
* **Exploitation et sauvegardes** : conteneur non root (`backend/Dockerfile`), `deployment/docker-compose.prod.yml` (seeding idempotent `python -m app.seed`, Uvicorn 1 worker + en-têtes proxy), `deployment/reverse-proxy/Caddyfile` (HTTPS Let's Encrypt), `analytics/run_analytics.py` (RFM, prévisions et politique de rétention) et scripts `backup_postgres.sh` / `restore_postgres.sh`.
* **Qualité** : 73 tests automatisés `pytest` passants (0 avertissement avec `httpx2`) et 0 erreur Pyright (`pyrightconfig.json`).
