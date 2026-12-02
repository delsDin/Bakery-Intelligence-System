# Module `customers` : Clients, Adresses et Notifications

## 1. Besoin métier et périmètre
* **Type** : Obligatoire (`required=True`).
* **Objectif** : Centraliser le fichier client CRM (créé en ligne, en boutique, via WhatsApp ou commande invité), le carnet d'adresses et les notifications sortantes.
* **Dépendances** : `core_auth`.

## 2. Règles métier
* Normalisation canonique des numéros de téléphone pour dédupliquer les fiches clients (`409 Conflict` sur doublon téléphone ou email).
* Rapprochement automatique d'une fiche client créée sans mot de passe (boutique, WhatsApp ou invité) lorsque le client crée son compte avec le même téléphone.
* Cloisonnement strict des adresses et du profil autonome (`/api/customers/me`).

## 3. Modèles, endpoints et permissions
* **Modèles** : `Customer`, `CustomerAddress`, `Notification`, `NotificationChannel`.
* **Endpoints** : `/api/customers/*`, `/api/notifications/*`.
* **Permissions** : `customers:read`, `customers:write`, `customers:notifications:send`.
* **Tests associés** : `tests/test_core_order_flow.py`, `tests/test_production_hardening.py`, `tests/test_notification_dispatcher.py`.
