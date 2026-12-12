# Plan d'implémentation des extensions avancées du Backend

**Périmètre :** Intégration de cinq modules complémentaires sur le socle FastAPI, SQLAlchemy 2.0 et PostgreSQL 16 existant : parrainage avec portefeuille non retirable, portail livreur et suivi GPS temps réel, commande conversationnelle client, assistant personnel actionnable et automatisation WhatsApp Cloud API.

## 1. Ordre d'implémentation et dépendances

1. **Module A : Parrainage multi-récompenses et portefeuille non retirable** (autonome, enrichit l'inscription client, les paramètres atelier et la création/finalisation de commande).
2. **Module B : Portail livreur, confirmation par PIN et suivi GPS temps réel** (ajoute le rôle `livreur`, la liaison `couriers.user_id`, la confirmation sécurisée et la diffusion WebSocket).
3. **Module C : Commande conversationnelle via l'assistant client** (ajoute la gestion de session `assistant_sessions` et l'étape de confirmation explicite avant appel à `order_service`).
4. **Module D : Assistant personnel actionnable avec confirmation** (ajoute `assistant_pending_actions` et exécution sécurisée sous RBAC après validation humaine).
5. **Module E : Automatisation WhatsApp Cloud API** (se branche sur le moteur conversationnel du Module C et sur les notifications sortantes).

## 2. Spécification détaillée par module

### Module A : Parrainage multi-récompenses et portefeuille non retirable

* **Modèle de données** :
  * Sur `customers` : `referral_code` (unique, généré automatiquement) et `wallet_balance` (`Numeric(12, 2)`, défaut `0.00`, `CHECK >= 0`).
  * Sur `orders` : `wallet_credit_used` (`Numeric(12, 2)`, défaut `0.00`, `CHECK >= 0`).
  * Sur `shop_settings` : `referral_enabled` (bool), `referral_reward_type` (`wallet_credit`, `discount` ou `gift`), `referral_reward_value` (`Numeric(12, 2)`), `referral_reward_label` (texte cadeau/promo), `referral_min_order_amount` (`Numeric(12, 2)`).
  * Table `referrals` : `referrer_id`, `referred_id` (unique), `status` (`en_attente`, `recompense`, `annule`), `reward_type`, `reward_value`, `reward_description`, `triggered_order_id`, `promo_code_generated`.
  * Table `wallet_transactions` : grand livre immuable (`customer_id`, `order_id`, `transaction_type` : `credit_parrainage` / `debit_commande` / `ajustement`, `amount`, `balance_after`, `description`).
* **Règles métier et anti-fraude** :
  * Code de parrainage accepté à l'inscription client (`referral_code` optionnel) ou rattaché avant toute commande ; auto-parrainage strictement interdit.
  * Récompense déclenchée uniquement lorsque la première commande du filleul atteint `terminee` et respecte `referral_min_order_amount` :
    * `wallet_credit` : crédite `wallet_balance` du parrain et ajoute une écriture `credit_parrainage` dans `wallet_transactions`.
    * `discount` : génère automatiquement un code promotionnel individuel à usage unique (`max_uses=1`) pour le parrain.
    * `gift` : attribue une récompense cadeau dans `loyalty_rewards` pour le parrain.
  * **Aucun retrait possible** : `wallet_balance` ne peut être utilisé qu'en déduction sur une commande (`use_wallet_credit: bool` dans `OrderCreate`), avec verrouillage transactionnel `with_for_update()`.
* **Endpoints (`/api/referrals`)** :
  * `GET /api/referrals/me` : code de parrainage, liste des filleuls, solde du portefeuille et historique des mouvements.
  * `GET /api/referrals/wallet/me` : consultation détaillée du solde et du grand livre `wallet_transactions`.
  * `GET /api/referrals` : suivi administrateur de tous les parrainages.

### Module B : Portail livreur et suivi GPS en temps réel

* **Modèle de données** :
  * Nouveau rôle seedé `livreur`.
  * Sur `couriers` : `user_id` (clé étrangère nullable vers `users.id`, unique).
  * Sur `deliveries` : `delivery_pin` (code à 6 chiffres généré à la création, visible du client et du back-office), `last_latitude`, `last_longitude`, `last_location_at`, `confirmed_at`, `proof_image_url`.
* **Endpoints et temps réel** :
  * `GET /api/deliveries/courier/mine` : livraisons assignées au livreur connecté.
  * `POST /api/deliveries/{delivery_id}/start` : démarre la tournée (`en_cours` + commande `en_livraison_ou_retrait`).
  * `POST /api/deliveries/{delivery_id}/location` : met à jour la position GPS (uniquement si `status == en_cours`) et diffuse aux abonnés WebSocket.
  * `POST /api/deliveries/{delivery_id}/confirm` : valide le code PIN client, passe la livraison en `livree` et la commande en `livree_ou_retiree`, et clôt le suivi GPS.
  * `GET /api/deliveries/order/{order_id}/tracking` : dernière position GPS et statut pour le client propriétaire ou le staff.
  * `WS /api/ws/deliveries/{order_id}` : diffusion temps réel de la position GPS (authentification par jeton JWT, arrêt automatique à la confirmation).

### Module C : Commande conversationnelle via l'assistant client

* **Modèle de données** : table `assistant_sessions` (`id`, `customer_id`, `channel`, `state`, `draft_json`, `expires_at`).
* **Parcours** : ajout d'articles par message naturel, sélection du mode retrait/livraison et zone, récapitulatif complet avec prix total, confirmation explicite déclenchant `order_service.create_order(...)`.

### Module D : Assistant personnel actionnable avec confirmation

* **Modèle de données** : table `assistant_pending_actions` (`id`, `user_id`, `action_type`, `summary`, `payload_json`, `status`, `expires_at`).
* **Actions encadrées** : changement de statut de commande, ajout/sortie de stock, mise à jour de prix ou disponibilité produit.
* **Validation humaine obligatoire** : proposition via `POST /api/assistant/staff`, puis exécution uniquement après appel à `POST /api/assistant/staff/actions/{action_id}/confirm` (ou annulation via `/cancel`), sous contrôle RBAC strict et journalisation `audit_logs`.

### Module E : Automatisation WhatsApp Cloud API

* **Configuration** : `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_APP_SECRET`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`.
* **Endpoints** : `GET /api/webhooks/whatsapp` (vérification Meta) et `POST /api/webhooks/whatsapp` (vérification HMAC `X-Hub-Signature-256`, liaison numéro client, routage vers l'assistant client conversationnel en canal `whatsapp`).
* **Notifications sortantes** : service `whatsapp_service.py` envoyant les confirmations de commande, mises en livraison (avec PIN) et alertes de parrainage, journalisé dans `notifications`.

## 3. Suivi d'avancement

* [x] **Module A : Parrainage et portefeuille non retirable (100 %)**
* [x] **Module B : Portail livreur et suivi GPS temps réel (100 %)**
* [x] **Module C : Commande conversationnelle client (100 %)**
* [x] **Module D : Assistant personnel actionnable (100 %)**
* [x] **Module E : Automatisation WhatsApp Cloud API (100 %)**
