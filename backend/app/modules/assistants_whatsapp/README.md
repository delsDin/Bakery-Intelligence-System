# Module `assistants_whatsapp` : Assistants Intelligents et Automatisation WhatsApp

## 1. Besoin métier et périmètre
* **Type** : Optionnel activable (`required=False`).
* **Objectif** : Offrir une commande conversationnelle aux clients (web et WhatsApp) et un assistant d'exploitation au personnel avec confirmation humaine obligatoire avant toute mutation.
* **Dépendances** : `catalog`, `orders`.

## 2. Règles métier
* Aucune écriture directe par l'assistant personnel : création d'une `AssistantPendingAction` expirant après 15 min et revérification RBAC (anti TOCTOU) au moment de la confirmation.
* Signature HMAC SHA-256 Meta en politique fail closed en production et envoi sortant non bloquant via `BackgroundTasks`.
* Purge périodique des sessions et actions expirées via la politique de conservation.

## 3. Modèles, endpoints et permissions
* **Modèles** : `AssistantSession`, `AssistantPendingAction`, `PendingActionStatus`.
* **Endpoints** : `/api/assistant/*`, `/api/webhooks/whatsapp`.
* **Permissions** : `assistants_whatsapp:staff:use`.
* **Tests associés** : `tests/test_assistants.py`, `tests/test_conversational_and_whatsapp.py`, `tests/test_security_controls.py`, `tests/test_backup_whatsapp_and_order_lifecycle.py`.
