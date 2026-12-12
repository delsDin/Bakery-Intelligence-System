# Plan de stratégie hybride de l'assistant WhatsApp

## 1. Vision et architecture à deux moteurs

L'assistant WhatsApp du moteur **Bakery Intelligence System** repose sur une architecture hybride combinant deux moteurs complémentaires et pilotables depuis le back-office administrateur :

* **Moteur A : Assistant IA conversationnel (API externe)**
  * Rôle : comprendre le langage naturel libre (phrases longues, fautes d'orthographe, reformulations, demandes multi-produits en une seule phrase, questions nuancées) et traduire l'intention en appels stricts aux services métier du backend (function calling / extraction structurée).
  * Invariant de sécurité : l'IA ne décide jamais des prix, des stocks, des remises ni des transitions d'état ; elle appelle exclusivement les services validés du backend pour garantir zéro hallucination métier.
* **Moteur B : Assistant conversationnel métier intégré au backend (déterministe)**
  * Rôle : fournir un moteur 100 % autonome, sans coût d'API externe, capable de gérer la quasi-totalité des scénarios clients et personnel par règles, détection d'intentions, menus guidés et machine à états (`AssistantSession`).
  * Invariant de continuité : il sert à la fois de moteur autonome (si l'IA est désactivée) et de filet de sécurité immédiat en cas de panne de l'API IA.

## 2. Pilotage administrateur et bascule automatique (failover)

### Paramètres configurables dans `ShopSettings` (`PATCH /api/settings`)
* `whatsapp_llm_enabled` (`bool`, défaut `false`) : active ou désactive le moteur IA externe.
* `whatsapp_rule_assistant_enabled` (`bool`, défaut `true`) : active ou désactive l'assistant métier intégré.
* `whatsapp_llm_provider` (`str`, ex. `gemini`, `openai`, `anthropic`) et `whatsapp_llm_model` (`str`).
* `whatsapp_llm_timeout_seconds` (`float`, défaut `8.0`) : délai maximal avant bascule.

### Règles d'orchestration et bascule automatique
1. **Si `whatsapp_llm_enabled=true` et `whatsapp_rule_assistant_enabled=true` (mode hybride recommandé)** :
   * Le message est d'abord soumis au moteur IA externe (avec le contexte de session et les outils autorisés pour le rôle de l'expéditeur).
   * En cas de **timeout**, **erreur réseau**, **quota épuisé (`429`)**, **erreur serveur (`5xx`)**, **clé manquante** ou **réponse structurée invalide**, l'orchestrateur bascule **automatiquement et de manière transparente** sur l'assistant métier intégré pour répondre au client sans interruption.
   * Un coupe-circuit léger (circuit breaker en mémoire : ex. 3 échecs consécutifs sur 60 s) passe temporairement en mode métier intégré pendant 5 minutes pour éviter d'ajouter de la latence sur chaque message, puis réessaie automatiquement l'API IA.
2. **Si seul `whatsapp_rule_assistant_enabled=true`** :
   * 100 % des messages sont traités par l'assistant métier intégré (coût zéro).
3. **Si seul `whatsapp_llm_enabled=true`** :
   * Les messages passent par l'API IA ; en cas d'indisponibilité totale, un message poli d'attente / escalade humaine est renvoyé et l'incident est journalisé.
4. **Si les deux sont désactivés** :
   * Le webhook continue d'enregistrer les messages entrants en base sans réponse automatique (mode prise en charge humaine directe).

## 3. Observabilité et traçabilité

* Chaque réponse journalise le moteur réellement utilisé (`engine_used`: `llm`, `rule_based`, `rule_based_fallback`) et la raison éventuelle de bascule (`fallback_reason`).
* Exposition dans `GET /api/system/metrics` du nombre d'appels IA, du nombre de bascules automatiques (`whatsapp_llm_fallbacks_total`) et de l'état du coupe-circuit.

## 4. Feuille de route de construction

### Phase 1 : Construire un assistant métier intégré complet et robuste (résolue et testée)
* [x] Parcours clients étendus (`customer_operations_service.py` + `actions_service.py`) : recherche par budget, panier multi-produits (`ajouter`, `retirer`, modification), code promo, message personnalisé sur gâteau, paiement Mobile Money, rappel sécurisé du code PIN, parrainage et portefeuille, avis produit, escalade humaine et annulation avant préparation.
* [x] Commandes personnel par grade (`staff_commands_service.py` + `whatsapp_service.py`) : `livreur` (tournées sans PIN, démarrage et confirmation PIN), `production` (planning du jour, démarrage/clôture fournées, commandes à préparer), `commercial` (détail commande, fiche client), `stocks_finances` (trésorerie, impayés, précision prévisions) et `admin` (santé système, métriques, génération planning, actions en attente).
* [x] Validé par `backend/tests/test_whatsapp_business_assistant.py` et `backend/tests/test_conversational_and_whatsapp.py`.

### Phase 2 : Orchestrateur hybride multi-LLM et coupe-circuit (résolue et testée)
* [x] Paramètres de pilotage dans `ShopSettings` (`whatsapp_llm_enabled`, `whatsapp_rule_assistant_enabled`, `whatsapp_llm_primary_provider`, `whatsapp_llm_fallback_order`, `whatsapp_llm_timeout_seconds`, migration Alembic `e5c7d9a14b32`).
* [x] Support multi-fournisseurs dans `llm_orchestrator.py` : **Gemini**, **OpenAI**, **Anthropic (Claude)** et **fournisseur personnalisé compatible OpenAI** (Groq, Mistral, OpenRouter, Ollama).
* [x] Bascule manuelle (`PATCH /api/settings` ou `/atelier utiliser llm <fournisseur>`, `/atelier activer ia`, `/atelier désactiver ia`) et bascule automatique en cascade entre fournisseurs avec coupe-circuit par fournisseur (`ProviderCircuitBreaker`), puis repli transparent vers l'assistant métier intégré.
* [x] Endpoints d'observabilité admin `GET /api/assistant/engine-status` et `POST /api/assistant/engine-reset-circuits`, validés par `backend/tests/test_whatsapp_hybrid_llm_orchestrator.py`.

