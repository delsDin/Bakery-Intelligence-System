# Fiche de besoin métier : Dispatcher réel de notifications multi-canaux

## 1. Identité et activation du module

* **Nom technique** : Extension du module socle `customers` (`backend/app/modules/customers/notification_service.py` et `notifications_router.py`)
* **Nom fonctionnel** : Dispatcher unifié de notifications multi-canaux (In-App, Email SMTP/API, SMS, WhatsApp)
* **Caractère** : Socle obligatoire (`in_app` toujours actif ; canaux externes `email`, `sms`, `whatsapp` activables indépendamment par configuration)
* **Dépendances déclarées** : `core_auth`, `customers` (et adaptateur `assistants_whatsapp` si `WHATSAPP_ENABLED=true`)

## 2. Besoins métier et objectifs

* **Problème résolu pour l'atelier** : jusqu'ici, les notifications étaient uniquement écrites en base de données sans envoi réel par Email ni SMS, et les événements métier clés (confirmation de commande, changement de statut, code PIN de livraison, réinitialisation de mot de passe) ne prévenaient pas automatiquement les clients.
* **Acteurs concernés** : Clients (connectés ou invités), Personnel (`admin`, `commercial` pour la supervision et la relance des notifications en échec).
* **Périmètre inclus** :
  * Envoi réel par **Email** via SMTP (TLS/SSL) ou API HTTP JSON générique (Resend, Brevo, Mailgun).
  * Envoi réel par **SMS** via passerelle HTTP JSON configurable.
  * Envoi réel par **WhatsApp** via l'adaptateur Meta Cloud API existant.
  * Mode `simule` propre lorsque le canal externe est désactivé (environnement local et tests).
  * Journalisation du statut (`en_cours`, `envoye`, `echec`, `simule`), de `external_message_id` et de `error_detail`.
  * Reprise manuelle (`POST /api/notifications/{notification_id}/retry`) et supervision (`GET /api/notifications`, `GET /api/notifications/channels-status`).
  * Branchement automatique sur les événements métier clés : création commande (avec code PIN livraison), transitions de statut commande, démarrage/confirmation livraison, demande de réinitialisation mot de passe.
* **Périmètre exclu** : campagnes emailing marketing de masse, file distribuée externe (Celery/RabbitMQ).

## 3. Règles métier explicites

* Une panne ou un délai d'un fournisseur externe (SMTP/SMS/WhatsApp) ne doit **jamais** faire échouer ni annuler une transaction métier (commande, livraison, mot de passe).
* Lorsque `BackgroundTasks` est disponible, l'envoi réseau externe est exécuté en arrière-plan et met à jour le statut final en base (`envoye` ou `echec` + `error_detail`).
* Un client sans adresse email (pour `email`) ou sans téléphone (pour `sms`/`whatsapp`) produit un statut `echec` explicite sans exception non gérée.
* Seule une notification au statut `echec` peut être relancée via `POST /api/notifications/{id}/retry`.

## 4. Modèles de données et politique de conservation

* **Table SQLAlchemy** : `notifications` existante (`id`, `customer_id`, `order_id`, `channel`, `title`, `message`, `status`, `external_message_id`, `error_detail`, `created_at`, `updated_at`). Aucune nouvelle migration DDL requise.
* **Politique de conservation** : déjà couverte par `RETENTION_NOTIFICATIONS_DAYS` (90 jours) dans `backend/app/core/retention.py`.

## 5. Permissions et sécurité

* `customers:notifications:send` (`admin`, `commercial`) : création manuelle, consultation back-office, état des canaux et relance des notifications en échec.
* Client connecté : lecture uniquement de ses propres notifications (`GET /api/notifications/customer/mine`).
* Aucun mot de passe SMTP ou clé API n'est jamais exposé dans les réponses HTTP ou les logs.

## 6. Contrat API et OpenAPI

* `GET /api/notifications/customer/mine` : liste paginée des notifications du client connecté.
* `GET /api/notifications` : liste paginée back-office filtrable par `channel`, `status`, `customer_id`, `order_id`.
* `GET /api/notifications/channels-status` : état d'activation de chaque canal (`in_app`, `email`, `sms`, `whatsapp`).
* `POST /api/notifications` : création et dispatch réel (ou simulé si canal désactivé) d'une notification.
* `POST /api/notifications/{notification_id}/retry` : relance d'une notification en échec.

## 7. Plan de tests et critères d'acceptation

* Dispatch Email SMTP (mock `smtplib.SMTP`), Email HTTP API, SMS HTTP API et WhatsApp (succès et échec avec `error_detail`).
* Mode simulé lorsque les canaux sont désactivés.
* Exécution non bloquante via `BackgroundTasks` avec mise à jour réelle du statut en base.
* Relance d'une notification en échec (`retry`) et rejet `400` sur une notification déjà envoyée.
* Déclenchement automatique sur création de commande (avec PIN), transition de statut, livraison et réinitialisation de mot de passe.
* Isolation RBAC (`403` pour rôles non autorisés).

