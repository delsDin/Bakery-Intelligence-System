# Référentiel des opérations client sur WhatsApp

Ce document recense l'ensemble des opérations qu'un client peut réaliser via WhatsApp et les actions backend exactes déclenchées par l'assistant métier.

## 1. Découverte du catalogue et informations atelier

### Consulter le catalogue et les catégories
* **Exemples de messages** : `menu`, `catalogue`, `vos produits`, `liste des gâteaux`, `catégories`.
* **Action backend** : lecture des `Category` et `Product` actifs et disponibles (`is_active=True`, `is_available=True`), triés par mise en avant. Retourne nom, prix unitaire et délai minimum de préparation (`min_prep_hours`).

### Rechercher un produit ou filtrer par budget
* **Exemples de messages** : `prix du gâteau chocolat`, `tarte citron disponible ?`, `produits moins de 10000`.
* **Action backend** : recherche normalisée (sans accents) sur `Product.name` / `description` et filtrage optionnel sur `base_price <= montant`.

### Consulter les promotions actives
* **Exemples de messages** : `promotions`, `offres du moment`, `code promo`.
* **Action backend** : lecture des `Promotion` actives dans la fenêtre `[start_date, end_date]` avec conditions (montant minimum, code, valeur de remise).

### Consulter horaires, zones et frais de livraison
* **Exemples de messages** : `horaires`, `vous êtes ouverts ?`, `zones de livraison`, `frais pour Akpakpa`, `délai de commande`.
* **Action backend** : lecture de `ShopSettings` (`opening_hours`, `closed_weekdays`, `min_order_hours`, `available_slots`, `address`, `phone`) et des `DeliveryZone` actives.

### Obtenir des recommandations personnalisées
* **Exemples de messages** : `que recommandez-vous ?`, `meilleures ventes`, `idée de gâteau`.
* **Action backend** : appel à `ml_service.recommend_for_customer` (ou meilleures ventes en démarrage à froid).

## 2. Parcours complet de prise de commande (session guidée)

### Démarrer ou enrichir un panier (mono ou multi-produits)
* **Exemples de messages** : `Je veux commander deux Tarte Citron`, `Ajouter 1 Box Cupcakes`, `Retirer Box Cupcakes`, `Modifier quantité à 3`.
* **Action backend** : création ou mise à jour du brouillon JSON dans `AssistantSession` (parsing chiffres et nombres en lettres français), recalcul immédiat du sous-total.

### Appliquer un code promo ou utiliser le portefeuille interne
* **Exemples de messages** : `Code promo FETE10`, `Utiliser mon solde portefeuille`.
* **Action backend** : validation du code promo via `promotions/service.py` (dates, quota, éligibilité produits, montant minimum) et calcul de la remise ; vérification du solde portefeuille parrainage (`referrals/service.py`).

### Personnaliser la commande (date, créneau et message sur gâteau)
* **Exemples de messages** : `Pour demain 15h`, `Message sur le gâteau : Joyeux Anniversaire Amina`.
* **Action backend** : enregistrement de `requested_datetime`, `requested_slot` et `custom_message` / `special_instructions` après vérification du délai minimum (`min_prep_hours` / `min_order_hours`) et des jours de fermeture (`closed_weekdays`, `closed_dates`).

### Choisir le mode de réception et collecter les coordonnées
* **Retrait à l'atelier** : `Retrait à l'atelier` (frais `0 FCFA`).
* **Livraison** : `Livraison` puis collecte de l'**adresse précise** (`collecting_address`), détection automatique de la `DeliveryZone` et calcul des frais.
* **Identité et contact** : collecte du **nom et prénom** (`collecting_customer_name`) et du **numéro d'appel** (`collecting_phone`, possibilité de répondre `même` pour le numéro WhatsApp).
* **Action backend** : mise à jour de `Customer` (`first_name`, `last_name`) et préparation de `DeliveryInput` (`recipient_name`, `recipient_phone`, `address`, `zone_id`, `fee`).

### Récapitulatif, modification et confirmation
* **Exemples de messages** : `Oui` (confirmer), `Non` / `Annuler` (abandonner le brouillon), `3 Tarte Citron` (corriger avant validation).
* **Action backend** : appel atomique à `order_service.create_order` (`channel=OrderChannel.WHATSAPP`), génération du code PIN de livraison (6 chiffres), passage de la session en `completed`, et envoi d'un message unique de confirmation contenant la référence `CMD-...`, le total et le code PIN.

## 3. Paiement de la commande

### Initier un paiement Mobile Money
* **Exemples de messages** : `Payer ma commande`, `Payer CMD-20261204-XXXXXX par Mobile Money`.
* **Action backend** : appel à `provider_service.initiate_mobile_money_payment` pour obtenir le lien `checkout_url` ou la référence de transaction à valider par le client.

### Vérifier le solde restant dû
* **Exemples de messages** : `Combien il me reste à payer ?`, `Statut paiement CMD-...`.
* **Action backend** : lecture de `Order.paid_amount` et `Order.balance_due`.

## 4. Suivi après-vente et annulation

### Suivre une commande et sa livraison
* **Exemples de messages** : `Où en est ma commande ?`, `Suivi CMD-20261204-XXXXXX`, `Mon code PIN`.
* **Action backend** : lecture des dernières commandes du client, statut courant, statut de `Delivery` (`en_attente`, `assignee`, `en_cours`, `livree`) et rappel du `delivery_pin` uniquement au client propriétaire.

### Demander l'annulation d'une commande
* **Exemples de messages** : `Annuler ma commande CMD-20261204-XXXXXX`.
* **Action backend** : autorisée uniquement si la commande est encore à un statut annulable (`nouvelle` ou `confirmee`, avant `en_preparation`) avec confirmation explicite ; déclenche `order_service.update_order_status(..., OrderStatus.CANCELLED)` (restitution promo, remboursement portefeuille et paiements).

## 5. Fidélité, parrainage, avis et support humain

### Consulter sa fidélité et son code de parrainage
* **Exemples de messages** : `Ma fidélité`, `Mes récompenses`, `Mon code parrainage`, `Mon solde portefeuille`.
* **Action backend** : lecture des commandes terminées, récompenses `LoyaltyReward`, code de parrainage (`Referral`) et solde `WalletTransaction`.

### Laisser un avis après commande livrée
* **Exemples de messages** : `Avis 5/5 sur Tarte Citron : délicieuse`.
* **Action backend** : création d'un `ProductReview` en attente de modération (`is_approved=False`) pour un produit effectivement commandé.

### Demander un conseiller humain
* **Exemples de messages** : `Parler à un humain`, `Service client`, `Réclamation`, `Problème avec ma commande`.
* **Action backend** : enregistrement d'une notification d'escalade pour l'équipe commerciale et réponse indiquant le numéro/horaire de prise en charge humaine.
* Pour tout autre message que l'assistant ne comprend pas, demander une intervention humaine
* La disponibilité d'une commande dépend de l'activation ou nom du module correspondant. En cas d'indisponibilité, demander l'intervention humain
