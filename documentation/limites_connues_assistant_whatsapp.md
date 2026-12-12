# Limites connues du module Assistant WhatsApp

Ce document recense les limites connues du module `backend/app/modules/assistants_whatsapp/` après la livraison des lots P0, P1, P2, P3 et de la passe de stabilisation production (`9cab7b9`). Ces points ne bloquent pas une mise en production standard (déploiement mono-worker), mais servent de feuille de route pour une V2 ou une montée en charge importante.

## 1. Scalabilité et déploiement multi-workers

* **Circuit breaker LLM en mémoire locale** : `llm_circuit_breaker` dans [llm_orchestrator.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/assistants_whatsapp/llm_orchestrator.py) est stocké par processus Python. En déploiement multi-workers ou multi-instances, chaque worker maintient son propre compteur et `POST /api/assistant/engine-reset-circuits` ne réinitialise que le worker qui reçoit la requête. Pour une forte charge multi-instances, un état partagé Redis est recommandé.
* **Cache et throttling Nominatim en mémoire locale** : `_NOMINATIM_CACHE` et la limite 1 req/s dans [location_service.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/assistants_whatsapp/location_service.py) sont locaux au processus.
* **Fichiers Markdown édités sur disque local** : `PUT /api/assistant/files/{kind}/{filename}` dans [assistant_router.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/assistants_whatsapp/assistant_router.py) écrit dans `prompts/` et `knowledge/` sur le système de fichiers local. En déploiement Docker/conteneur, un volume persistant monté sur ces dossiers est nécessaire.

## 2. Traitement asynchrone et reprise sur crash

* **Médias lourds traités dans la requête webhook** : le téléchargement et le traitement des notes vocales (Groq Whisper) et des images (LLM Vision) s'exécutent de manière synchrone dans la route webhook (`3` à `8 s` en moyenne). Pour un volume élevé de messages simultanés, il faudra déplacer ce traitement dans une file de tâches dédiée (ex. Celery / Redis / ARQ).
* **Reprise après redémarrage serveur** : les messages restés au statut `pending` pendant la fenêtre de debounce lors d'un arrêt brutal du serveur ne disposent pas encore d'une tâche planifiée de rattrapage au démarrage.

## 3. Fonctionnalités métier et UX WhatsApp (V2)

* **Photo modèle sur mesure** : l'image d'inspiration envoyée par un client sur WhatsApp est analysée par le LLM Vision pour décrire la création, mais n'est pas encore archivée et rattachée à la fiche commande pour affichage direct à l'atelier (en cours d'intégration).
* **Enrichissements interactifs WhatsApp Meta** :
  * Ajout possible du message natif `location_request_message` à l'étape `collecting_address` (bouton natif de partage GPS).
  * Ajout possible du bouton `cta_url` pour ouvrir directement le lien de paiement Mobile Money (`checkout_url`).
  * Harmonisation des libellés de `suggestions` dépassant 20 caractères (limite Meta pour les boutons de réponse rapide).
* **Observabilité avancée** : les compteurs de latence par fournisseur et de consommation de tokens (`usage`) ne sont pas encore persistés en base de données.

