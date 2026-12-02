# Inventaire complet des fonctionnalités actuelles du Backend

**Application :** Bakery Intelligence System API (FastAPI, SQLAlchemy 2.0, PostgreSQL 16, Alembic)  
**Volume actuel :** 128 opérations REST réparties sur 108 chemins, 1 endpoint WebSocket temps réel, 37 tables relationnelles, 9 migrations Alembic, 2 assistants intelligents actionnables, suivi comportemental utilisateur, commande invité et liens de promotion, automatisation WhatsApp Cloud API, 5 modules Data Science/ML et 53 tests automatisés (0 avertissement, 0 erreur Pyright).

## 1. Authentification, sessions et sécurité (`/api/auth`)

* `POST /api/auth/staff/login` : connexion personnel par email et mot de passe (`bcrypt`), émission d'un `access_token` (60 min) et d'un `refresh_token` (7 jours) liés à `token_version`, sous contrôle de rate limiting par IP réelle (`X-Forwarded-For`).
* `GET /api/auth/staff/me` : consultation du profil du membre du personnel connecté.
* `POST /api/auth/staff/change-password` : modification du mot de passe personnel (8 caractères min.) avec incrémentation de `token_version` (invalidation immédiate de toutes les sessions antérieures) et journalisation dans `audit_logs`.
* `POST /api/auth/staff/logout-all` : révocation immédiate de toutes les sessions actives du membre du personnel.
* `POST /api/auth/customer/register` : inscription client avec normalisation automatique du numéro de téléphone, rapprochement d'une fiche créée manuellement en boutique, mot de passe 8 caractères min. et rate limiting.
* `POST /api/auth/customer/login` : connexion client par numéro de téléphone normalisé et mot de passe sous contrôle de rate limiting.
* `GET /api/auth/customer/me` : consultation du profil du client connecté.
* `POST /api/auth/customer/change-password` : changement de mot de passe client avec invalidation de toutes les sessions antérieures.
* `POST /api/auth/customer/logout-all` : révocation immédiate de toutes les sessions actives du client.
* `POST /api/auth/refresh` : renouvellement et rotation des jetons `access` et `refresh` après vérification du type de jeton et de `token_version`.
* `POST /api/auth/password-reset/request` : génération d'un jeton temporaire signé (30 min) lié à `token_version`, sous rate limiting, sans divulgation du jeton en production.
* `POST /api/auth/password-reset/confirm` : réinitialisation du mot de passe avec jeton strictement à usage unique et révocation des anciennes sessions.

## 2. Personnel et rôles cumulables (`/api/users`)

* `GET /api/users/roles` : liste des 5 rôles cumulables seedés (`admin`, `commercial`, `production`, `stocks_finances`, `livreur`).
* `GET /api/users` : liste de tous les comptes personnel (réservé `admin`).
* `POST /api/users` : création d'un compte personnel avec attribution de un ou plusieurs rôles cumulables et journalisation d'audit.
* `PATCH /api/users/{user_id}` : mise à jour du nom, téléphone, statut actif et rôles d'un compte personnel.

## 3. Gestion des clients et carnet d'adresses (`/api/customers`)

* `GET /api/customers` : recherche paginée de clients par nom, prénom ou téléphone (`admin`, `commercial`).
* `POST /api/customers` : création manuelle d'une fiche client avec normalisation et déduplication sur le numéro de téléphone (`409` en cas de doublon).
* `GET /api/customers/{customer_id}` : fiche client enrichie incluant nombre de commandes valides, total dépensé et date de dernière commande.
* `PATCH /api/customers/{customer_id}` : mise à jour administrative d'une fiche client (préférences, notes, statut).
* `PATCH /api/customers/me` : mise à jour autonome du profil par le client connecté.
* `GET /api/customers/me/addresses` : liste des adresses enregistrées par le client connecté.
* `POST /api/customers/me/addresses` : ajout d'une adresse de livraison au carnet du client.
* `DELETE /api/customers/me/addresses/{address_id}` : suppression d'une adresse du client connecté.
* `GET /api/customers/me/recommendations` : recommandations produits personnalisées basées sur l'historique d'achats, les favoris et les co-occurrences (avec repli sur les meilleures ventes).

## 4. Catalogue, catégories, options et recommandations (`/api/categories`, `/api/products`)

* `GET /api/categories` : liste publique des catégories actives (ou toutes en administration).
* `POST /api/categories` : création d'une catégorie avec unicité du slug (`admin`).
* `PATCH /api/categories/{category_id}` : modification ou désactivation d'une catégorie (`admin`).
* `GET /api/products` : catalogue public paginé filtrable par catégorie, mise en avant (`featured`), nouveauté (`is_new`), disponibilité et recherche textuelle.
* `GET /api/products/{product_id}` : détail public d'un produit actif et de ses options de personnalisation.
* `GET /api/products/{product_id}/recommendations` : recommandations publiques de produits complémentaires (co-occurrence avec `confidence` et `lift`, plus repli démarrage à froid sur la catégorie puis le catalogue global).
* `POST /api/products` : création d'un produit, de ses options et de son coût d'emballage avec journalisation d'audit (`admin`).
* `PATCH /api/products/{product_id}` : mise à jour d'un produit (prix, disponibilité, délai minimum de préparation, statut) avec journalisation des changements de prix (`admin`).
* `POST /api/products/{product_id}/options` : ajout d'une option de personnalisation (taille, parfum, décoration, supplément tarifaire).

## 5. Médias, compression WebP et galerie (`/api/media`, `/media/*`)

* `POST /api/media/upload` : téléversement administrateur dans un dossier autorisé (`products`, `gallery`, `promotions`, `proofs`) avec validation MIME, limite de taille (5 Mo), décodage réel Pillow, correction d'orientation EXIF, redimensionnement proportionnel (max 1600 px), conversion WebP et journal d'audit.
* `POST /api/media/delivery-proof` : téléversement par un `livreur` ou `admin` d'une photo preuve de livraison (compressée en WebP dans `proofs`) avec journal d'audit.
* `POST /api/media/products/{product_id}/image` : téléversement de la photo d'un produit, mise à jour automatique de `product.image_url` et suppression automatique de l'ancienne image WebP locale.
* `GET /api/media/gallery` : consultation publique des photos de réalisations de l'atelier.
* `DELETE /api/media/{folder}/{filename}` : suppression sécurisée d'un média avec validation stricte du nom de fichier et journal d'audit.
* `GET /media/*` : service statique direct des images WebP compressées avec en-tête `Cache-Control: public, max-age=31536000, immutable`.

## 6. Recettes, ingrédients et production (`/api/recipes`)

* `GET /api/recipes/ingredients` : liste des ingrédients et de leurs stocks/coûts (`admin`, `production`, `stocks_finances`).
* `POST /api/recipes/ingredients` : création d'un ingrédient avec unité, coût unitaire, stock initial et seuil d'alerte (`admin`, `stocks_finances`).
* `PATCH /api/recipes/ingredients/{ingredient_id}` : mise à jour d'un ingrédient (coût, seuil d'alerte, unité).
* `POST /api/recipes` : création ou remplacement de la recette d'un produit avec calcul immédiat du coût ingrédients, coût emballage, coût total de fabrication et marge brute estimée.
* `GET /api/recipes/product/{product_id}` : consultation détaillée de la recette (instructions, rendement, liste des ingrédients et quantités).
* `GET /api/recipes/product/{product_id}/cost` : consultation de la fiche de coût et de marge brute estimée d'un produit.
* `GET /api/recipes/production-needs` : calcul en temps réel des besoins totaux en matières premières pour toutes les commandes confirmées, en attente de production ou en préparation, avec détection des ruptures potentielles.

## 7. Commandes multicanales (`/api/orders`)

* `POST /api/orders/guest` : création d'une commande sans compte (invité) sous contrôle de rate limiting, avec prise en charge d'un coupon (`promotion_code`) ou d'un lien de promotion (`promotion_link_token`), rattachement CRM par téléphone normalisé et émission d'un jeton de suivi sécurisé (`guest_access_token`).
* `GET /api/orders/guest/{reference}` : consultation sécurisée de la commande invité grâce à sa référence et son jeton `guest_access_token` (vérification temps constant).
* `POST /api/orders/customer` : création d'une commande web par le client connecté avec personnalisation (options et message), contrôle du délai minimum de préparation (`min_prep_hours` et `min_order_hours`), application d'un code promo ou d'un lien de promotion valide et tarification automatique par zone de livraison.
* `GET /api/orders/customer/mine` : historique paginé des commandes du client connecté.
* `GET /api/orders/customer/mine/{order_id}` : détail d'une commande appartenant au client connecté (protection anti-accès croisé).
* `POST /api/orders` : saisie manuelle d'une commande multicanale (`atelier`, `whatsapp`, `phone`, `sms`, `web`) par le personnel (`admin`, `commercial`) avec historisation complète des prix, coûts et options.
* `GET /api/orders` : liste paginée de toutes les commandes filtrable par statut, canal et client.
* `GET /api/orders/{order_id}` : détail complet d'une commande (lignes, paiements, livraison, soldes).
* `PATCH /api/orders/{order_id}/status` : transition contrôlée par machine à états stricte (10 statuts : `nouvelle`, `confirmee`, `en_attente_production`, `en_preparation`, `prete`, `en_livraison_ou_retrait`, `livree_ou_retiree`, `terminee`, `annulee`, `refusee`), option `auto_deduct_stock` déduisant atomiquement les ingrédients des recettes au passage en préparation, et journalisation d'audit.

## 8. Paiements, acomptes et soldes (`/api/payments`)

* `POST /api/payments` : enregistrement d'un paiement espèces ou Mobile Money (avec référence externe), vérification que le moyen de paiement est actif dans `shop_settings`, garde-fou anti-surpaiement, recalcul atomique de `paid_amount` et `balance_due` sur la commande, et journalisation d'audit.
* `PATCH /api/payments/{payment_id}` : validation, rejet ou annulation d'un paiement (`en_attente`, `confirme`, `rejete`, `annule`) avec recalcul automatique du solde de la commande.
* `GET /api/payments` : liste paginée des paiements filtrable par commande (`admin`, `commercial`, `stocks_finances`).
* `GET /api/payments/customer/mine` : historique paginé des paiements du client connecté.

## 9. Promotions et campagnes (`/api/promotions`)

* `GET /api/promotions` : liste publique des promotions actives dans leur période de validité (ou toutes en administration).
* `GET /api/promotions/link/{token_or_code}` : résolution publique d'un lien de promotion partageable (`share_token` ou `code`), vérification de validité et journalisation optionnelle de la visite comportementale (`promo_link_visit`).
* `POST /api/promotions/validate` : validation publique d'un coupon (`promotion_code`) ou d'un lien de promotion (`promotion_link_token`) sur un panier estimatif avant commande.
* `POST /api/promotions` : création d'une offre (pourcentage plafonné à 100 % ou montant fixe, code promo unique, jeton de lien partageable `share_token` généré automatiquement ou personnalisé, dates valides, montant minimum, limite d'utilisation, ciblage produit via `promotion_products`) et journalisation d'audit (`admin`).
* `PATCH /api/promotions/{promotion_id}` : modification, ciblage ou désactivation d'une promotion (`admin`).
* `GET /api/promotions/{promotion_id}/stats` : statistiques d'une campagne (commandes, ventes, remises accordées, marge brute estimée).

## 10. Stocks et mouvements (`/api/inventory`)

* `GET /api/inventory/alerts` : liste des ingrédients dont le stock courant est inférieur ou égal au seuil d'alerte (`admin`, `production`, `stocks_finances`).
* `GET /api/inventory/movements` : historique paginé des mouvements de stock filtrable par ingrédient.
* `POST /api/inventory/movements` : enregistrement d'une entrée, sortie, ajustement ou perte (`WASTE`) avec verrouillage transactionnel `with_for_update()`, contrôle de stock suffisant et journalisation d'audit.

## 11. Fournisseurs et achats d'approvisionnement (`/api/suppliers`, `/api/purchases`)

* `GET /api/suppliers` : liste paginée des fournisseurs (`admin`, `stocks_finances`).
* `POST /api/suppliers` : création d'un fournisseur avec unicité du nom.
* `PATCH /api/suppliers/{supplier_id}` : mise à jour ou désactivation d'un fournisseur.
* `GET /api/purchases` : historique paginé des achats filtrable par fournisseur.
* `POST /api/purchases` : saisie d'un achat d'ingrédients déclenchant atomiquement la hausse des stocks, le recalcul du coût unitaire moyen pondéré (CUMP), les mouvements de stock d'entrée, la dépense associée (`matieres_premieres`) et le journal d'audit.

## 12. Livraisons, portail livreur et suivi GPS temps réel (`/api/deliveries`, `/api/ws/deliveries`)

* `GET /api/deliveries/zones` : consultation publique des zones de livraison actives et de leurs tarifs.
* `POST /api/deliveries/zones` : création d'une zone tarifée (`admin`).
* `PATCH /api/deliveries/zones/{zone_id}` : modification du tarif, du délai estimé ou du statut d'une zone (`admin`).
* `GET /api/deliveries/couriers` : liste des livreurs enregistrés (`admin`, `commercial`).
* `POST /api/deliveries/couriers` : ajout d'un livreur avec liaison optionnelle `user_id` vers un compte personnel `livreur` et unicité du téléphone.
* `PATCH /api/deliveries/couriers/{courier_id}` : mise à jour d'un livreur.
* `GET /api/deliveries/courier/mine` : liste des livraisons assignées au compte livreur connecté (`livreur`, `admin`).
* `POST /api/deliveries/{delivery_id}/start` : démarrage de la tournée (`en_cours` et commande `en_livraison_ou_retrait`) avec diffusion WebSocket et journal d'audit.
* `POST /api/deliveries/{delivery_id}/location` : remontée des coordonnées GPS (uniquement en cours de tournée) et diffusion temps réel aux abonnés WebSocket.
* `POST /api/deliveries/{delivery_id}/confirm` : confirmation de remise au client après vérification du code PIN à 6 chiffres (généré automatiquement à la commande) et preuve photo optionnelle, clôture du suivi GPS et passage de la commande à `livree_ou_retiree`.
* `GET /api/deliveries/order/{order_id}/tracking` : dernière position GPS et statut de livraison pour le client propriétaire de la commande, l'invité muni de son `guest_token`, ou le staff.
* `WS /api/ws/deliveries/{order_id}` : flux WebSocket authentifié par JWT diffusant en temps réel l'instantané initial, les positions GPS et la confirmation de livraison.
* `GET /api/deliveries` : liste paginée des livraisons filtrable par statut.
* `PATCH /api/deliveries/{delivery_id}` : affectation d'un livreur via `courier_id` (passage automatique en `assignee`), mise à jour du créneau et du statut de livraison.

## 13. Dépenses opérationnelles (`/api/expenses`)

* `GET /api/expenses` : liste paginée des dépenses filtrable par catégorie et par plage de dates (`admin`, `stocks_finances`).
* `POST /api/expenses` : enregistrement d'une dépense (matières premières, emballages, transport, énergie, autre) avec journalisation d'audit.

## 14. Fidélité, favoris, avis clients et parrainage (`/api/engagement`, `/api/referrals`)

* `GET /api/engagement/favorites` : liste des produits favoris du client connecté.
* `POST /api/engagement/favorites/{product_id}` : ajout idempotent d'un produit en favori.
* `DELETE /api/engagement/favorites/{product_id}` : suppression d'un favori.
* `POST /api/engagement/reviews` : soumission d'un avis noté de 1 à 5 étoiles par un client connecté (en attente de modération).
* `GET /api/engagement/products/{product_id}/reviews` : lecture publique des avis approuvés d'un produit.
* `PATCH /api/engagement/reviews/{review_id}/moderate` : approbation ou masquage d'un avis par l'administrateur.
* `GET /api/engagement/loyalty/me` : calcul de la progression fidélité du client connecté et déblocage automatique des récompenses selon le palier configuré dans `shop_settings`.
* `GET /api/referrals/me` : code de parrainage unique du client, liste des filleuls et solde portefeuille interne non retirable (`wallet_withdrawable=false`).
* `GET /api/referrals/wallet/me` : solde interne et grand livre `wallet_transactions` (crédits parrainage et débits sur commandes, aucun retrait possible).
* `GET /api/referrals` : supervision back-office de l'ensemble des parrainages (`admin`, `commercial`).
* Déclenchement automatique des récompenses configurables (`wallet_credit`, `discount` code promo individuel `max_uses=1`, ou `gift` cadeau fidélité) lorsque la première commande éligible du filleul atteint `terminee`, et déduction optionnelle du crédit interne (`use_wallet_credit=true`) sur les futures commandes.

## 15. Notifications (`/api/notifications`)

* `GET /api/notifications/customer/mine` : liste paginée des notifications du client connecté.
* `POST /api/notifications` : création d'une notification (`in_app`, `email`, `whatsapp`, `sms`) par le personnel (`admin`, `commercial`).

## 16. Paramètres globaux de l'atelier (`/api/settings`)

* `GET /api/settings/public` : lecture publique des informations de l'atelier (nom, contact, horaires, créneaux, délai minimum, moyens de paiement acceptés, règles de fidélité, texte de présentation).
* `GET /api/settings` : lecture des paramètres côté back-office (`admin`).
* `PATCH /api/settings` : modification à chaud des paramètres de l'atelier avec journalisation d'audit (`admin`).

## 17. Tableau de bord, exports et Data Science / ML (`/api/analytics`)

* `GET /api/analytics/dashboard` : indicateurs clés (CA du jour, CA du mois, CA filtré, commandes en attente, livraisons en attente, encaissements, soldes clients, dépenses, alertes stock, top produits vendus, produits les plus rentables, évolution journalière des ventes) filtrables par période, canal, statut, produit et catégorie.
* `GET /api/analytics/exports/orders` : export téléchargeable CSV (UTF-8 BOM) ou Excel (`.xlsx`) des commandes filtrées.
* `GET /api/analytics/exports/profitability` : export CSV ou Excel de la rentabilité estimée par produit (unités, CA, coût, marge brute, taux de marge).
* `GET /api/analytics/exports/expenses` : export CSV ou Excel des dépenses filtrées.
* `GET /api/analytics/segments` : segmentation RFM en lecture seule (`Champions`, `Fideles`, `A potentiel`, `A risque`, `Inactifs`), détection de migration (`previous_segment_label`, `segment_changed`, `churn_alert`) et filtres `?segment=` et `?churn_only=true`.
* `POST /api/analytics/segments/refresh` : recalcul et persistance des segments RFM (`admin`).
* `GET /api/analytics/forecasts/sales` : prévision en lecture seule des ventes (1 à 90 jours) avec moyenne pondérée, tendance amortie, saisonnalité hebdomadaire (dès 14 jours) et métriques de backtesting (`MAE`, `MAPE`).
* `POST /api/analytics/forecasts/sales/refresh` : recalcul et historisation des prévisions dans `sales_forecasts` (`admin`).
* `GET /api/analytics/forecasts/history` : consultation de l'historique des prévisions persistées et de leurs erreurs `MAE`/`MAPE`.
* `GET /api/analytics/forecasts/ingredients` : prévision des besoins en matières premières intégrant le taux de perte historique (`WASTE`) et une marge de sécurité paramétrable (`safety_margin_pct`, défaut 10 %).
* `GET /api/analytics/promotions` : évaluation comparative des campagnes promotionnelles (CA, remises, marge nette, panier moyen et écart par rapport au panier hors promotion).

## 18. Assistants intelligents et automatisation WhatsApp (`/api/assistant`, `/api/webhooks/whatsapp`)

* `POST /api/assistant/customer` : assistant dédié aux visiteurs publics et aux clients authentifiés, supportant le parcours de commande conversationnelle multi-étapes (panier, retrait ou livraison avec zone, récapitulatif et confirmation explicite) sans aucune exposition de données internes ou tierces.
* `POST /api/assistant/staff` : assistant interne réservé au personnel authentifié (`401`/`403` sinon), cloisonné par rôle RBAC sur les analyses (stocks, production, finances, RFM, promotions, prévisions) et capable de proposer des actions d'écriture (changement de statut commande, mouvement de stock, modification de prix produit) sans mutation immédiate.
* `GET /api/assistant/staff/actions` : liste des actions proposées en attente de validation pour l'utilisateur connecté.
* `POST /api/assistant/staff/actions/{action_id}/confirm` : confirmation humaine explicite exécutant l'action proposée (réservée à l'auteur) avec journalisation d'audit.
* `POST /api/assistant/staff/actions/{action_id}/cancel` : annulation d'une action en attente sans modification en base.
* `GET /api/webhooks/whatsapp` : vérification du défi Meta (`hub.mode=subscribe`, `hub.verify_token`).
* `POST /api/webhooks/whatsapp` : réception des messages WhatsApp entrants vérifiée par signature HMAC SHA-256 (`X-Hub-Signature-256`), liaison/création automatique du client par numéro, commande conversationnelle en canal `whatsapp` et journalisation des réponses dans `notifications`.

## 19. Suivi comportemental utilisateur (`/api/tracking`)

* `POST /api/tracking/events` : collecte publique (ou authentifiée si JWT client présent, rate limitée) d'un événement comportemental (`page_view`, `product_view`, `product_dwell`, `click`, `search`, `add_to_cart`, `remove_from_cart`, `promo_link_visit`, `checkout_start`, `order_completed`) avec temps passé (`duration_ms`), profondeur de défilement (`scroll_depth_pct`), élément cliqué (`element_id`) et métadonnées JSON.
* `POST /api/tracking/events/batch` : ingestion par lot jusqu'à 50 événements comportementaux en une seule requête.
* `POST /api/tracking/link-session` : rattachement rétroactif des événements anonymes d'une `session_id` au compte client lors de sa connexion ou inscription.
* `GET /api/tracking/analytics/summary` : synthèse comportementale (`admin`, `commercial`) incluant volumes, sessions uniques, produits les plus consultés, produits les plus regardés longtemps (temps moyen et cumulé), éléments les plus cliqués, top recherches et entonnoir de conversion.
* `GET /api/tracking/analytics/customers/{customer_id}` : profil comportemental d'un client (centres d'intérêt produits par temps passé et vues, recherches récentes, clics récents).

## 20. Audit, système, socle technique et exploitation

* `GET /api/audit-logs` : consultation paginée et filtrable du journal d'audit des opérations sensibles (`admin`).
* `GET /health` : vérification de disponibilité de l'API et de la connexion PostgreSQL (`SELECT 1`).
* **Socle technique transversal** :
  * 37 tables SQLAlchemy 2.0 avec contraintes `CHECK`, clés étrangères nommées et index composites, gérées par 9 migrations Alembic vérifiées en `upgrade head` et `downgrade base`.
  * En-têtes de sécurité HTTP (`X-Request-ID`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Strict-Transport-Security` en production), désactivation de `/docs` et `/redoc` en production, garde-fou `SECRET_KEY` en production et gestionnaire global d'exceptions 500.
  * Journalisation structurée JSON pour toutes les requêtes HTTP et exceptions.
  * Script batch analytique planifiable par cron (`analytics/run_analytics.py`).
  * Déploiement conteneurisé non root (`backend/Dockerfile`, `deployment/docker-compose.yml`, `deployment/docker-compose.prod.yml` avec seeding idempotent et en-têtes proxy Uvicorn, `deployment/reverse-proxy/Caddyfile` HTTPS automatique Let's Encrypt) et scripts de sauvegarde/restauration PostgreSQL (`backup_postgres.sh` avec rotation 14 jours et support `rclone`, `restore_postgres.sh`).
  * Qualité vérifiée : 53 tests automatisés `pytest` passants (0 avertissement avec `httpx2`) et 0 erreur Pyright (`pyrightconfig.json`).

