# Référentiel des commandes WhatsApp du personnel par grade

Les membres du personnel actifs (`User.is_active=True`) dont le numéro `User.phone` est enregistré en base accèdent à l'assistant atelier sur WhatsApp en préfixant leur message par `/atelier ` ou `/a ` ou `/staff` ou `/s` (ou `!atelier ` ou `!a ` ou `!staff` ou `!s`).

Toute commande d'écriture sensible suit le cycle **proposition puis confirmation explicite** (`/atelier confirmer <id>` ou `/atelier annuler <id>`) et est journalisée dans `audit_logs`.

## 1. Grade `livreur` (Tournées et livraisons)

* **Consulter mes livraisons assignées du jour**
  * Commande : `/atelier mes livraisons` ou `/a m-l`
  * Action backend : liste les `Delivery` assignées au livreur connecté (`en_attente`, `assignee`, `en_cours`), avec adresse, téléphone client et créneau, **sans jamais exposer le code PIN client**.
* **Démarrer une livraison**
  * Commande : `/atelier démarrer livraison #<id>` ou `/a d-l` (ou référence `CMD-...`)
  * Action backend : vérifie que la commande est `prete`, passe la livraison à `en_cours` et la commande à `en_livraison_ou_retrait`, puis notifie le client.
* **Confirmer la remise avec code PIN client**
  * Commande : `/atelier livrer #<id> pin 589184`
  * Action backend : vérifie le code PIN en temps constant (avec rate limiting), passe la livraison à `livree` et la commande à `livree_ou_retiree`.
* **Restrictions RBAC** : aucun accès au chiffre d'affaires, aux marges, aux stocks, aux prix ni aux commandes des autres livreurs.

## 2. Grade `production` (Atelier, fournées et recettes)

* **Consulter les commandes à préparer**
  * Commande : `/atelier commandes à préparer` ou `/a a-p` ou `/atelier commandes en attente` ou `/a c-a`
  * Action backend : liste les commandes `confirmee`, `en_attente_production` et `en_preparation` triées par urgence (`requested_datetime`).
* **Consulter les besoins en matières premières et ruptures**
  * Commande : `/atelier besoins production` ou `/a b-p` ou `/atelier alertes stock` ou `/a a-s`
  * Action backend : appelle `compute_production_ingredient_needs` et liste les ingrédients sous `min_stock_alert`.
* **Consulter le planning de fabrication du jour**
  * Commande : `/atelier planning du jour` ou `/a p-j`
  * Action backend : appelle `compute_daily_summary` et liste les `ProductionBatch` du jour avec progression (`progress_percent`) et capacité restante.
* **Faire avancer une fournée ou une étape**
  * Commandes : `/atelier démarrer fournée #<id>`, `/atelier terminer étape #<step_id> fournée #<id>`, `/atelier terminer fournée #<id> produit 24 perte 1`
  * Action backend : appelle `planning_service` (`transition_production_batch_status`, `update_production_step`).
* **Faire avancer le statut production d'une commande**
  * Commandes : `/atelier passer CMD-... en preparation`, `/atelier passer CMD-... prete`
  * Action backend : propose puis applique la transition validée via `order_service.update_order_status` (avec déstockage optionnel).
* **Déclarer une perte matière première**
  * Commande : `/atelier perte 2 kg Farine`
  * Action backend : propose puis enregistre un mouvement `StockMovementType.WASTE` verrouillé (`with_for_update`).
* **Consulter les prévisions matières premières**
  * Commande : `/atelier prévisions ingrédients`
  * Action backend : appelle `ml_service.forecast_ingredient_needs(horizon_days=7)`.

## 3. Grade `commercial` (Ventes, clients, commandes et promotions)

* **Consulter et gérer les commandes**
  * Commandes : `/atelier commandes en attente`, `/atelier détail CMD-...`, `/atelier confirmer commande CMD-...`, `/atelier refuser commande CMD-...`, `/atelier annuler commande CMD-...`
  * Action backend : lecture et transitions commerciales autorisées via `order_service.update_order_status` (avec confirmation explicite pour toute écriture).
* **Consulter une fiche client**
  * Commande : `/atelier client +229...` ou `/atelier client Amina`
  * Action backend : retourne le nombre de commandes, le total dépensé, le solde portefeuille et le segment RFM.
* **Enregistrer un encaissement client**
  * Commande : `/atelier encaisser 5000 especes CMD-...`
  * Action backend : propose puis enregistre un `Payment` confirmé avec contrôle anti-surpaiement.
* **Suivre les promotions et la segmentation RFM**
  * Commandes : `/atelier performance promos`, `/atelier segments rfm`, `/atelier clients à risque`
  * Action backend : appelle `ml_service.evaluate_promotions_performance` et `ml_service.compute_rfm_segments`.
* **Consulter les prévisions de ventes**
  * Commande : `/atelier prévisions ventes`
  * Action backend : appelle `ml_service.forecast_product_sales(horizon_days=7)`.

## 4. Grade `stocks_finances` (Stocks, achats, dépenses et rentabilité)

* **Suivre les stocks et alertes**
  * Commandes : `/atelier alertes stock`, `/atelier besoin matières premières`
  * Action backend : liste les ruptures et besoins agrégés.
* **Enregistrer une entrée, sortie ou ajustement de stock**
  * Commandes : `/atelier entrée stock 10 kg Farine`, `/atelier sortie stock 2 kg Beurre`
  * Action backend : propose puis enregistre le `StockMovement` transactionnel.
* **Suivre la trésorerie, les dépenses et les impayés**
  * Commandes : `/atelier chiffre d'affaires`, `/atelier encaissements du jour`, `/atelier impayés clients`, `/atelier dépenses du mois`
  * Action backend : agrège les KPI financiers du tableau de bord (`analytics_ml`).
* **Enregistrer une dépense opérationnelle**
  * Commande : `/atelier dépense 15000 electricite Facture SBEE`
  * Action backend : propose puis crée un enregistrement `Expense` journalisé dans `audit_logs`.
* **Consulter les prévisions d'achats ingrédients et la précision des prévisions**
  * Commandes : `/atelier prévisions ingrédients`, `/atelier précision prévisions`
  * Action backend : appelle `forecast_ingredient_needs` et `get_forecast_accuracy_report`.

## 5. Grade `admin` (Supervision globale, catalogue et configuration)

L'administrateur hérite de **toutes les commandes des grades précédents** (`livreur`, `production`, `commercial`, `stocks_finances`), plus les commandes de gouvernance suivantes :

* **Gestion catalogue et tarifs**
  * Commandes : `/atelier changer prix <Produit> à <Montant>`, `/atelier désactiver produit <Produit>`, `/atelier activer produit <Produit>`
  * Action backend : proposition puis mise à jour du produit après confirmation explicite.
* **Gestion de la capacité atelier**
  * Commandes : `/atelier capacité 2026-12-10 100 unités`, `/atelier générer planning 2026-12-10`
  * Action backend : appelle `upsert_daily_capacity` et `generate_batches_from_orders`.
* **Pilotage des moteurs d'assistant WhatsApp (stratégie hybride)**
  * Commandes : `/atelier statut assistant`, `/atelier activer ia`, `/atelier désactiver ia`, `/atelier mode assistant métier`
  * Action backend : lecture ou mise à jour de `ShopSettings` (`whatsapp_llm_enabled`, `whatsapp_rule_assistant_enabled`) avec audit.
* **Supervision système et santé**
  * Commandes : `/atelier santé système`, `/atelier métriques`, `/atelier statut canaux`
  * Action backend : retourne les métriques clés (`http_requests_total`, `error_rate_5xx_pct`, `active_websocket_connections`, état Mobile Money et canaux de notifications).
* **Gestion des actions en attente**
  * Commandes : `/atelier actions en attente`, `/atelier confirmer <id>`, `/atelier annuler <id>`
  * Action backend : liste, confirme ou annule les `AssistantPendingAction` en respectant l'isolation d'auteur.

## 6. Règles transversales de sécurité

* **Zéro exécution silencieuse sur écriture** : toute commande qui crée, modifie ou annule des données (statut commande, prix, stock, paiement, dépense, configuration) passe par une confirmation explicite (`/atelier confirmer <id>`).
* **Recontrôle RBAC à la confirmation** : si un rôle est retiré entre la proposition et la confirmation, l'exécution est refusée.
* **Audit complet** : chaque commande confirmée écrit une entrée `AuditLog` avec `user_id`, action et détails.
* La disponibilité d'une commande dépend de l'activation ou nom du module correspondant. En cas d'indisponibilité, mettre un message de commande non autorisée
