# Module `assistants_whatsapp` : Assistant Intelligent 100 % LLM et Automatisation WhatsApp

## 1. Vue d'ensemble et périmètre

* **Type de module** : Optionnel activable (`required=False`).
* **Dépendances** : `catalog`, `orders`.
* **Architecture** : Moteur client **100 % LLM multi-fournisseurs** (Gemini, OpenAI, Anthropic, fournisseur compatible OpenAI personnalisé) avec bascule automatique en cascade, coupe-circuit par fournisseur et escalade humaine automatique en cas d'indisponibilité.
* **Canaux couverts** :
  * **WhatsApp Cloud API (Meta)** : clients (texte, notes vocales, photos, localisation GPS, liens Google Maps/OSM, clics boutons interactifs) et personnel interne (conversation libre RBAC, commandes `/atelier` et mode `/commande`).
  * **API REST Web / Dashboard** : assistant web client, assistant personnel par grade, boîte de réception humaine, gestion des escalades, édition à chaud des prompts et fiches de connaissances.

## 2. Structure des fichiers du module

* **Routeurs REST** :
  * `whatsapp_router.py` : vérification webhook Meta (`GET /api/webhooks/whatsapp`) et ingestion HMAC SHA-256 (`POST /api/webhooks/whatsapp`).
  * `assistant_router.py` : 19 endpoints REST sous `/api/assistant/*` (assistants web, actions confirmées, statut moteur, escalades, handoffs, boîte de réception, conversations RGPD, édition fichiers Markdown).
* **Cœur d'orchestration et services métier** :
  * `whatsapp_service.py` : pipeline webhook, déduplication `wamid`, file d'agrégation multi-messages (`FOR UPDATE SKIP LOCKED`), envoi texte, images, templates hors 24 h, boutons interactifs natifs et marquage `status="read"` tardif.
  * `llm_orchestrator.py` : orchestration multi-LLM, schéma Pydantic tolérant aux champs `null`, mode JSON natif, circuit breaker, synthèse `consult_knowledge`, vision multimodale et conversation libre personnel.
  * `actions_service.py` : machine à états de commande multi-étapes, extraction multi-champs en un seul message (`upsert_order`), commandes sur mesure (devis + photo modèle), actions staff confirmées (`AssistantPendingAction`).
  * `customer_operations_service.py` : opérations client après-commande (suivi, paiement Mobile Money, rappel code PIN, annulation avant préparation, parrainage/portefeuille, recherche par budget, avis produit, demande humain).
  * `staff_commands_service.py` : commandes opérationnelles par grade RBAC (`livreur`, `production`, `commercial`, `stocks_finances`, `admin`) et pilotage des escalades.
  * `assistant_service.py` : moteur web client/personnel, génération de photos produits et réponses structurées.
  * `escalation_service.py` : gestion des destinataires d'escalade, silence du bot (reprise auto 10 h), relais des messages clients et filet de secours `IN_APP` vers les administrateurs.
  * `customer_memory_service.py` : historique persistant (`assistant_conversation_messages`), mémoire long terme (`Customer.preferences`, allergies illimitées), effacement RGPD complet et purge périodique.
  * `knowledge_service.py` : recherche et chargement de la base de connaissances Markdown à la demande.
  * `location_service.py` : résolution sécurisée anti-SSRF des liens Google Maps / OpenStreetMap / Apple Maps / Waze et géocodage inverse Nominatim avec cache et throttling 1 req/s.
  * `media_service.py` : téléchargement borné des médias Meta Graph API et transcription vocale Groq Whisper guidée par glossaire externe.
  * `models.py` : 6 modèles SQLAlchemy (`AssistantSession`, `AssistantPendingAction`, `AssistantEscalationRecipient`, `AssistantHumanHandoff`, `WhatsAppInboundMessage`, `AssistantConversationMessage`).
  * `permissions.py` : permission granulaire `assistants_whatsapp:staff:use`.
* **Fichiers Markdown éditables à chaud** :
  * `prompts/regles_assistant.md` : règles de cadrage, extraction multi-champs et anti-injection de l'assistant client.
  * `prompts/regles_assistant_personnel.md` : règles de cadrage de l'assistant personnel.
  * `prompts/glossaire_whisper.md` : vocabulaire pâtisserie et quartiers locaux (Cotonou, Calavi, etc.) pour Groq Whisper.
  * `knowledge/*.md` : fiches `allergenes_et_ingredients.md`, `atelier_et_evenements.md`, `conservation_et_degustation.md`, `politique_commande_et_annulation.md`.

## 3. Modèles de base de données

1. `AssistantSession` : sessions de commande multi-étapes, mode `/commande` personnel et mémorisation temporaire des photos modèles (`whatsapp_media_ref`).
2. `AssistantPendingAction` : actions d'écriture proposées par l'assistant personnel en attente de confirmation humaine explicite (expiration 15 min, verrou `FOR UPDATE`).
3. `AssistantEscalationRecipient` : membres du personnel inscrits pour recevoir les alertes d'escalade (WhatsApp et/ou in-app).
4. `AssistantHumanHandoff` : état de prise en charge humaine active (silence bot, reprise manuelle ou automatique après `WHATSAPP_HANDOFF_AUTO_RESUME_HOURS`, 10 h par défaut).
5. `WhatsAppInboundMessage` : file d'entrée assurant la déduplication immédiate par `external_message_id` (`in:<wamid>`) et l'agrégation multi-messages (debounce).
6. `AssistantConversationMessage` : historique persistant des échanges client, bot et réponses humaines de l'atelier.

## 4. Endpoints REST exposés

### Webhook Meta WhatsApp (`/api/webhooks/whatsapp`)
* `GET /api/webhooks/whatsapp` : vérification initiale Meta (`hub.challenge`).
* `POST /api/webhooks/whatsapp` : réception signée HMAC SHA-256 des messages entrants et accusés de livraison (`sent`, `delivered`, `read`, `failed`).

### API Assistant et Back-office (`/api/assistant`)
* `POST /api/assistant/customer` : assistant public / client authentifié sous rate limiting.
* `POST /api/assistant/staff` : assistant personnel web avec commandes par grade et audit.
* `GET /api/assistant/staff/actions` : liste paginée des actions en attente de confirmation.
* `POST /api/assistant/staff/actions/{action_id}/confirm` : confirmation et exécution transactionnelle (`FOR UPDATE`).
* `POST /api/assistant/staff/actions/{action_id}/cancel` : annulation d'une action en attente.
* `GET /api/assistant/engine-status` : état du moteur LLM, fournisseurs configurés, vision et coupe-circuits.
* `POST /api/assistant/engine-reset-circuits` : réinitialisation manuelle des coupe-circuits LLM.
* `GET /api/assistant/escalation-recipients` : liste des destinataires d'escalade.
* `POST /api/assistant/escalation-recipients` : ajout ou mise à jour d'un destinataire.
* `DELETE /api/assistant/escalation-recipients/{user_id}` : retrait d'un destinataire.
* `GET /api/assistant/handoffs` : liste des prises en charge humaines actives (`admin` / `commercial`).
* `POST /api/assistant/handoffs/{customer_id}/pause` : mise en pause manuelle du bot depuis le dashboard.
* `POST /api/assistant/handoffs/{customer_id}/reply` : réponse humaine directe vers WhatsApp, historisée dans le fil client.
* `POST /api/assistant/handoffs/{customer_id}/resume` : réactivation manuelle du bot.
* `GET /api/assistant/conversations` : boîte de réception paginée SQL des fils clients récents (`admin` / `commercial`).
* `GET /api/assistant/conversations/{customer_id}` : historique complet d'un client.
* `DELETE /api/assistant/conversations/{customer_id}` : effacement RGPD complet (messages, préférences, sessions, adresses, handoffs, file entrante).
* `GET /api/assistant/files` : lecture des fichiers `prompts/*.md` et `knowledge/*.md` (`admin`).
* `PUT /api/assistant/files/{kind}/{filename}` : édition à chaud sans redéploiement + synchronisation vers Cloudflare R2 (`bakery-private`).

## 5. Variables d'environnement principales

* **WhatsApp Meta** : `WHATSAPP_ENABLED`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_API_VERSION`, `WHATSAPP_DEFAULT_LANGUAGE`, `WHATSAPP_TEMPLATE_ORDER_UPDATE`, `WHATSAPP_DEBOUNCE_SECONDS`, `WHATSAPP_HANDOFF_AUTO_RESUME_HOURS`, `WHATSAPP_MAX_MEDIA_SIZE_MB`, `PUBLIC_BASE_URL`.
* **Fournisseurs LLM** : `GEMINI_API_KEY` / `GEMINI_MODEL`, `OPENAI_API_KEY` / `OPENAI_MODEL`, `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL`, `CUSTOM_LLM_API_KEY` / `CUSTOM_LLM_MODEL` / `CUSTOM_LLM_API_BASE_URL` / `CUSTOM_LLM_SUPPORTS_VISION`.
* **Audio (Groq Whisper)** : `GROQ_API_KEY`, `GROQ_API_BASE_URL`, `TRANSCRIPTION_MODEL`.
* **Stockage Cloudflare R2 (photos sur mesure et synchro `.md`)** : `R2_ENABLED`, `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET_NAME` (`bakery-media`), `R2_PRIVATE_BUCKET_NAME` (`bakery-private`), `R2_PUBLIC_BASE_URL`.

## 6. Lancer le serveur et tester en local sur WhatsApp

### Option A : Test local rapide sans compte Meta (simulateur CLI)
Permet de tester l'intégralité du pipeline webhook (LLM, commandes, GPS, images, vocaux, escalade, mode `/commande`) directement dans le terminal :

```bash
cd backend
.venv/bin/python scripts/chat_assistant_cli.py
```

Commandes utiles dans le CLI : `/status`, `/reset`, `/gps <lat> <lon>`, `/image <chemin>`, `/audio <chemin>`, `/commande` ... `/fin`, `/quit`.

### Option B : Test réel sur WhatsApp depuis votre machine locale
1. **Renseigner `backend/.env`** :
   * `WHATSAPP_ENABLED=true`
   * `WHATSAPP_VERIFY_TOKEN=<votre_jeton_libre>`
   * `WHATSAPP_APP_SECRET=<app_secret_meta>`
   * `WHATSAPP_ACCESS_TOKEN=<token_meta_cloud_api>`
   * `WHATSAPP_PHONE_NUMBER_ID=<phone_number_id_meta>`
   * Au moins un fournisseur LLM configuré (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` ou `CUSTOM_LLM_*`) et `GROQ_API_KEY` pour les vocaux.
2. **Appliquer les migrations et lancer le serveur FastAPI** :
   ```bash
   cd backend
   .venv/bin/alembic upgrade head
   .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
   ```
3. **Exposer le port 8000 en HTTPS** (Meta exige une URL HTTPS publique) :
   * Avec `ngrok` :
     ```bash
     ngrok http 8000
     ```
   * Ou avec `cloudflared` (Cloudflare Tunnel gratuit) :
     ```bash
     cloudflared tunnel --url http://localhost:8000
     ```
4. **Mettre à jour `PUBLIC_BASE_URL` dans `backend/.env`** avec l'URL HTTPS générée (ex. `https://xxxx.ngrok-free.app`) si vous n'utilisez pas Cloudflare R2 pour les photos produits, puis redémarrer `uvicorn`.
5. **Configurer le webhook dans Meta for Developers** (*WhatsApp > Configuration > Webhook*) :
   * **URL de rappel** : `https://<votre-url-https>/api/webhooks/whatsapp`
   * **Jeton de vérification** : exactement la valeur de `WHATSAPP_VERIFY_TOKEN`
   * Cliquer sur *Vérifier et enregistrer*, puis s'abonner au champ **`messages`**.
6. **Activer l'assistant IA** (si ce n'est pas déjà fait) via `PATCH /api/settings` (`{"whatsapp_llm_enabled": true}`) ou en envoyant `/atelier activer ia` depuis un numéro personnel admin.

### Suite de tests automatisés
* `backend/tests/assistants_whatsapp/` (11 fichiers de tests dédiés) + `backend/tests/core/test_cloudflare_r2_storage.py`.
* **Inventaire détaillé de toutes les fonctionnalités** : voir `documentation/modules/inventaires/inventaire_fonctionnalites_assistant.md`.
