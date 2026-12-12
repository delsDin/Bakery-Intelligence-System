# Analyse du module assistant WhatsApp et des améliorations demandées

Base analysée : branche `backend`, commit `c47f549`. Version révisée selon les décisions validées (section 4). Module : [assistants_whatsapp](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/assistants_whatsapp) (environ 4 900 lignes réparties sur 12 fichiers). Améliorations source : [note-test-llm-whatsapp.md](file:///home/dels/Bureau/Bakery%20Intelligence%20System/documentation/note-test-llm-whatsapp.md).

## 1. État actuel du module

### 1.1 Architecture

```mermaid
flowchart TD
    META["Webhook Meta (POST)"] --> WS["whatsapp_service.process_incoming_webhook"]
    WS -->|"type != text"| UNSUP["Réponse 'format non supporté'"]
    WS -->|"/atelier ou /staff"| STAFF["Assistant personnel (RBAC 5 grades)"]
    WS -->|"texte client"| ORCH["llm_orchestrator.answer_whatsapp_customer_hybrid"]
    ORCH --> MEM["Mémoire glissante (10 messages, 4 h)"]
    ORCH --> LLM["LLM multi-fournisseurs + coupe-circuit"]
    LLM -->|"action JSON"| ACT["actions_service.apply_structured_order_action"]
    LLM -->|"query_*"| INFO["assistant_service (infos)"]
    ORCH -->|"repli"| RULE["Assistant métier à règles"]
    ACT --> ORD["order_service.create_order"]
```

### 1.2 Ce qui fonctionne bien

- **Webhook sécurisé** : signature HMAC Meta vérifiée (refus en production si secret absent), déduplication par `wamid`, accusés de livraison `sent/delivered/read/failed`, bascule automatique sur template Meta hors fenêtre de 24 h (erreur `131047`).
- **Orchestration LLM robuste** : 4 fournisseurs (`gemini`, `openai`, `anthropic`, `custom`), ordre de bascule configurable, coupe-circuit par fournisseur, repli transparent sur l'assistant métier, pilotage admin (API et `/atelier`).
- **Conversation cadrée** : mémoire des 10 derniers messages, contexte de commande en cours injecté dans le prompt, actions JSON exécutées et validées par le backend (le LLM ne calcule jamais un prix ni ne crée seul une commande).
- **Parcours de commande** : panier multi-produits, corrections, digressions, livraison/retrait, adresse, nom, téléphone, code promo, message personnalisé, confirmation avec PIN de livraison.
- **Opérations client étendues** : suivi, fidélité, parrainage, paiement Mobile Money, rappel du PIN, avis, annulation avant préparation, escalade.
- **Assistant personnel** : 5 grades avec RBAC et confirmation explicite des actions d'écriture.
- **Qualité** : 95 tests verts, `pyright` sans erreur, CLI de test local ([chat_assistant_cli.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/scripts/chat_assistant_cli.py)).

### 1.3 Faiblesses et bugs détectés lors de l'analyse

> [!WARNING]
> Deux bugs réels de détection par sous-chaîne peuvent annuler ou confirmer une commande par erreur.

1. **Annulation intempestive** ([actions_service.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/assistants_whatsapp/actions_service.py), début de `try_handle_customer_order_flow`) : le test `"non" in norm` s'applique à toutes les étapes. Une adresse comme **"Menontin"** (quartier de Cotonou) contient `non` et **annule la commande**. Correctif : comparaison par mot entier (`\bnon\b`) et annulation limitée aux messages courts.
2. **Confirmation intempestive** (étape `awaiting_confirmation`) : `"ok" in norm` est vrai pour **"Dantokpa"**, `"oui"` peut aussi apparaître dans des mots plus longs. Une demande de modification d'adresse vers Dantokpa **valide la commande**. Même correctif par mot entier.
3. **Traitement synchrone dans la requête webhook** : l'appel LLM (jusqu'à 8 s par fournisseur, en cascade) est fait avant de répondre `200` à Meta. Meta peut renvoyer le même message ; la clé de déduplication n'est enregistrée qu'après la réponse, donc un double traitement reste possible pendant l'appel LLM. C'est aussi le principal obstacle aux points "plusieurs messages", "audio" et "image".
4. **Escalade humaine incomplète** ([customer_operations_service.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/modules/assistants_whatsapp/customer_operations_service.py)) : une simple `Notification` IN_APP rattachée **au client** (et non au personnel), aucun envoi WhatsApp au personnel, et le bot continue de répondre pendant que l'humain intervient.
5. **Date de commande jamais demandée** : `Order.requested_datetime` et `requested_slot` existent et `order_service` sait valider le délai minimum, mais l'assistant crée des commandes sans date. La planification de production perd cette information.
6. **Options de personnalisation ignorées** : le catalogue a des `ProductOption` (taille, parfum, décoration, `price_delta`) et `OrderItemCreate.option_ids` existe, mais l'assistant ne les propose jamais.
7. **Mémoire stockée dans `assistant_sessions`** avec un état détourné (`conversation_memory`) et une durée de 4 h : pas de mémoire long terme, pas d'historique consultable par le personnel.
8. **Règles du LLM codées en dur** dans `_build_grounded_system_prompt` : toute modification impose un redéploiement.
9. **Dette technique** : appel via `inspect.signature` pour compatibilité de tests, fonction privée `_answer_customer_info_or_operation` utilisée entre modules, sortie LLM non validée par un schéma Pydantic.
10. **Réponse libre `chat` non contrôlée** : le LLM pourrait annoncer un prix ou une remise inventés. Un filtre de sortie (montants FCFA absents du catalogue) serait prudent.

## 2. Analyse des améliorations demandées

Pour chaque point : constat, solution proposée, complexité estimée (faible, moyenne, élevée).

### 2.1 Demander pour quand le client veut le produit

- **Constat** : champs `requested_datetime` et `requested_slot` présents, `ShopSettings.available_slots`, `closed_weekdays`, `closed_dates`, `min_order_hours` et `Product.min_prep_hours` existent déjà. Aujourd'hui `min_order_hours` vaut 24 par défaut.
- **Décision** : la date est **obligatoire** dans le parcours WhatsApp. **Aucun délai minimum imposé par défaut** : c'est l'administrateur qui le fixe dans les paramètres.
- **Solution** :
  1. Nouvelle étape `collecting_date` après le panier, action LLM `set_requested_date` (date ISO et heure ou créneau).
  2. Le parseur à règles comprend "demain", "samedi", "le 12", "dans 2 jours", "ce soir 18h".
  3. Contrôles toujours actifs : date passée refusée, jours fermés (`closed_weekdays`, `closed_dates`) refusés.
  4. Délai minimum : nouveaux paramètres admin `whatsapp_enforce_min_delay` (désactivé par défaut) et `min_order_hours` passé à 0 par défaut. Le délai produit `min_prep_hours` n'est appliqué que si l'admin l'active.
  5. Heure libre acceptée ; si `available_slots` est renseigné, l'assistant propose ces créneaux sans les imposer, sauf réglage contraire de l'admin.
- **Complexité** : moyenne (une migration pour les nouveaux paramètres). **Priorité haute** (impact direct sur la production).

### 2.2 Localisation précise (quartier, repère, position GPS)

- **Constat** : toute adresse de 3 caractères ou plus est acceptée ("Cotonou" passe). Les messages `location` WhatsApp sont refusés comme média non supporté. `CustomerAddress` (rue, quartier, ville, instructions) n'est pas utilisé.
- **Solution** :
  1. Référentiel léger des départements, communes et arrondissements (fichier de données) pour détecter une adresse trop vague et redemander le quartier et un repère.
  2. Accepter les messages `type = location` (latitude, longitude, nom) et les stocker dans la livraison.
  3. Sauvegarder l'adresse dans `CustomerAddress` et la proposer au client la fois suivante ("Livraison à Menontin, près de l'église comme la dernière fois ?").
- **Complexité** : moyenne (une migration pour les coordonnées GPS sur la livraison).

### 2.3 Toujours proposer la personnalisation

- **Constat** : `ProductOption` disponible mais inexploitée ; seul un message libre est possible.
- **Solution** : après l'ajout d'un produit ayant des options actives, étape `collecting_customization` : l'assistant liste les options en puces (avec supplément), accepte "non merci", et transmet `option_ids` à la commande. Le prompt reçoit les options de chaque produit. Prévoir un indicateur produit "personnalisable" si l'on veut aussi poser la question sans options prédéfinies (message sur gâteau).
- **Complexité** : moyenne.

### 2.4 Lire tous les messages envoyés à la suite

- **Constat** : chaque message est traité et répondu isolément, ce qui produit plusieurs réponses désordonnées.
- **Solution** : file d'attente avec temporisation (debounce). Le webhook enregistre le message entrant puis répond `200` immédiatement. Un worker attend 4 à 6 secondes sans nouveau message du même client, concatène les messages en attente et produit **une seule réponse** qui traite tout. Verrou par client pour éviter les traitements parallèles.
- **Complexité** : élevée, mais elle résout aussi le bug 3 (traitement synchrone) et prépare l'audio et l'image. Une première version sans Celery est possible (tâche asyncio en mémoire, compatible avec le worker unique actuel), puis Redis/ARQ si plusieurs workers.

### 2.5 Règles métier dans un fichier texte

- **Constat** : prompt système codé en dur.
- **Solution** : fichier `backend/app/modules/assistants_whatsapp/prompts/regles_assistant.md` lu à chaque appel avec cache sur la date de modification (aucun coût notable). Variables injectées par le code (`{shop_name}`, catalogue, contexte de commande). Le format JSON de sortie reste dans le code pour garantir la compatibilité avec le parseur. Option ultérieure : surcharge éditable depuis l'interface admin.
- **Complexité** : faible. **Gain rapide**.

### 2.6 Base de connaissances de l'atelier consultée à la demande

- **Constat** : seul `ShopSettings.about_text` existe ; tout est injecté à chaque requête.
- **Décision** : **fichiers Markdown versionnés dans le dépôt**.
- **Solution** :
  1. Dossier `backend/app/modules/assistants_whatsapp/knowledge/` de fiches Markdown courtes (allergènes, conservation, politique d'annulation, histoire de l'atelier, conseils de choix, événements), chacune avec un en-tête titre et mots-clés.
  2. Le prompt ne contient que la **liste des titres**. Le LLM émet `consult_knowledge` avec le sujet ; le backend récupère la ou les fiches par mots-clés et fait un second appel LLM avec l'extrait. Index chargé en mémoire et rechargé si un fichier change.
  3. Les données métier vivantes (prix, stock, promos, zones) restent lues en base, jamais copiées dans la base de connaissances.
- **Complexité** : moyenne. Coût : un second appel LLM uniquement quand c'est nécessaire.

### 2.7 Mémoire par client

- **Constat** : mémoire de 4 h seulement ; `Customer.preferences` et `Customer.notes` existent mais ne sont pas utilisés.
- **Solution** :
  1. Table dédiée `assistant_conversation_messages` (client, rôle, contenu, canal, date) qui remplace le détournement de `assistant_sessions`. Elle sert aussi de fil de discussion consultable par le personnel.
  2. Profil client résumé (`Customer.preferences` en JSON) : produits favoris, adresse habituelle, allergies, dates importantes (anniversaires), ton préféré. Mis à jour par le backend après chaque commande et par une action LLM `remember_preference` validée.
  3. Résumé injecté dans le prompt : "Client fidèle, 4 commandes, aime la Tarte Citron, livré à Menontin."
  4. Respect RGPD : durée de conservation dans [retention.py](file:///home/dels/Bureau/Bakery%20Intelligence%20System/backend/app/core/retention.py) et effacement sur demande.
- **Complexité** : moyenne (une migration).

### 2.8 Mode commande pour le personnel (`/commande`)

- **Constat** : le personnel n'a que des commandes à préfixe ; son numéro crée aussi une fiche client.
- **Décision** : **tout le personnel actif** peut utiliser ce mode.
- **Solution** : `/commande` active un mode persistant (session `staff_ordering`, expiration 30 min, `/fin` pour quitter). Les messages suivants passent par le parcours conversationnel client, mais l'assistant demande d'abord le téléphone et le nom du **client final**, crée ou retrouve sa fiche, et enregistre la commande avec `created_by_user_id` (traçabilité de l'auteur) et le canal `atelier`. Journalisation dans l'audit. Le récapitulatif final reste soumis à confirmation explicite.
- **Complexité** : moyenne.

### 2.8 bis Conversation libre du personnel avec l'assistant (sans `/atelier`)

- **Constat** : le personnel doit aujourd'hui préfixer chaque message par `/atelier` ou `/staff`. Le mécanisme d'actions en attente de confirmation (`AssistantPendingAction`) et le RBAC par grade existent déjà.
- **Demande** : un membre du personnel converse directement et naturellement avec l'assistant, qui l'aide dans **son rôle**. Toute modification exige une **autorisation manuelle**.
- **Solution** :
  1. **Routage par numéro** : si l'expéditeur correspond à un `User` actif, le message part vers l'assistant personnel (et non client). Le préfixe `/atelier` reste accepté pour compatibilité. `/commande` bascule vers le mode commande (2.8).
  2. **Assistant personnel LLM** : prompt dédié tenant compte des grades de l'utilisateur, mémoire glissante propre, et liste d'outils filtrée par RBAC (un livreur ne voit que ses tournées, la production les fournées, etc.).
  3. **Lecture libre, écriture contrôlée** : les questions (stocks, planning, impayés, commandes à préparer) sont répondues directement. Toute action d'écriture (statut de commande, mouvement de stock, prix, livraison) crée une `AssistantPendingAction` avec un récapitulatif clair ; rien n'est exécuté avant la réponse explicite "confirmer 12" ou "annuler 12". Le RBAC est revérifié au moment de la confirmation (déjà en place).
  4. **Exception de sécurité** : la confirmation de livraison par PIN reste une action directe pour le livreur, car le PIN fait déjà office d'autorisation.
  5. **Repli** : si le LLM est indisponible, les commandes à règles actuelles continuent de fonctionner.
- **Complexité** : moyenne à élevée. **Point d'attention** : un membre du personnel qui veut commander pour lui-même passe par `/commande`.

### 2.9 Lecture des images

- **Constat** : refusées comme média non supporté.
- **Solution** : téléchargement via l'API Graph (`GET /{media_id}` puis URL signée avec le jeton), limites de taille et de type, envoi au LLM en multimodal. Ajout d'une capacité `vision` par fournisseur : Gemini, GPT-4o et Claude la supportent, le fournisseur `custom` actuel (`gpt-oss-120b`) non. Si aucun fournisseur compatible n'est disponible, escalade humaine. Cas d'usage : photo de gâteau modèle, capture de paiement, photo de réclamation. Les captures de paiement ne doivent jamais valider un paiement automatiquement.
- **Complexité** : élevée.

### 2.10 Envoi de photos produits

- **Constat** : `Product.image_url` existe et les médias sont servis par l'application, mais l'envoi WhatsApp ne gère que le texte.
- **Solution** : fonction d'envoi `type = image` (lien HTTPS public ou upload préalable sur Meta pour obtenir un `media_id`), action LLM `send_product_photo`, et envoi automatique de la photo quand un client demande un produit précis. Nécessite une variable `PUBLIC_BASE_URL` pour construire des URL absolues accessibles par Meta.
- **Complexité** : faible à moyenne. **Gain rapide et très visible**.

### 2.11 Lecture des messages audio

- **Constat** : refusés.
- **Décision** : **Groq Whisper (gratuit)**.
- **Solution** : téléchargement du fichier `ogg/opus` via l'API Graph, transcription par Groq `whisper-large-v3` (endpoint compatible OpenAI `/audio/transcriptions`, nouvelles variables `GROQ_API_KEY` et `TRANSCRIPTION_MODEL`), puis traitement comme un texte. Mention dans la politique de confidentialité, car l'audio est envoyé à un tiers. En cas d'échec ou de transcription vide : message "Nous n'arrivons pas à transcrire votre message vocal, un membre de l'atelier va prendre le relais." et escalade automatique (point 2.12).
- **Complexité** : moyenne (dépend du point 2.4 pour ne pas bloquer le webhook).

### 2.12 Notification du personnel pour toute intervention humaine

- **Constat** : notification IN_APP mal ciblée, pas de WhatsApp au personnel, le bot ne se met pas en pause.
- **Décision** : les destinataires sont des membres du personnel **explicitement autorisés et enregistrés en base** (admin, commercial ou autre grade). Le bot **se tait** après une escalade.
- **Solution** :
  1. Table `assistant_escalation_recipients` (utilisateur, canaux WhatsApp et application, actif) gérée par l'admin via l'API, au lieu d'un rôle implicite. Aucun destinataire ne reçoit d'alerte sans y être inscrit.
  2. Fonction centrale `escalate_to_human(customer, reason, context)` appelée par toutes les causes : demande explicite, audio non transcrit, image non lisible, échec répété du LLM, mode `llm_only` indisponible, réclamation.
  3. Envoi WhatsApp au personnel désigné (template Meta si hors fenêtre de 24 h), notification IN_APP liée à l'utilisateur et diffusion temps réel par le WebSocket existant.
  4. **Mode prise en charge humaine** : dès l'escalade, le bot se tait pour ce client (statut `human_handoff` enregistré). Les messages entrants sont transmis au personnel. Le bot reprend sur réactivation manuelle (`rendre la main au client ...` ou bouton dans l'application web) ou **automatiquement au bout de 10 h** si aucune réactivation manuelle n'a eu lieu. Le personnel peut répondre au client depuis WhatsApp ou depuis l'application web.
- **Complexité** : moyenne. **Priorité haute** (fiabilité perçue par le client).

## 3. Feuille de route proposée

```mermaid
flowchart LR
    L1["Lot 1 : correctifs et gains rapides"] --> L2["Lot 2 : socle asynchrone et escalade"]
    L2 --> L3["Lot 3 : commande complète"]
    L3 --> L3B["Lot 3 bis : assistant personnel conversationnel"]
    L3B --> L4["Lot 4 : connaissance et mémoire"]
    L4 --> L5["Lot 5 : multimédia"]
```

1. **Lot 1, correctifs et gains rapides** (1 à 2 jours)
   - Correction des bugs "Menontin" et "Dantokpa" (mots entiers), avec tests.
   - Désactivation par défaut de l'assistant métier (`whatsapp_rule_assistant_enabled = False` par défaut).
   - Règles du LLM dans un fichier Markdown (2.5).
   - Envoi de photos produits (2.10).
   - Validation Pydantic de la sortie LLM et nettoyage de la dette technique.
2. **Lot 2, socle asynchrone et escalade** (3 à 4 jours)
   - Accusé `200` immédiat, file de messages et temporisation multi-messages (2.4).
   - Destinataires d'escalade en base, notifications et silence du bot (2.12).
3. **Lot 3, commande complète** (3 jours)
   - Date obligatoire, délai minimum réglable par l'admin (2.1).
   - Localisation précise, messages GPS et adresses enregistrées (2.2).
   - Options de personnalisation (2.3).
   - Mode `/commande` pour tout le personnel (2.8).
4. **Lot 3 bis, assistant personnel conversationnel** (2 à 3 jours)
   - Conversation libre sans `/atelier`, outils filtrés par grade, écritures soumises à confirmation (2.8 bis).
5. **Lot 4, connaissance et mémoire** (3 jours)
   - Table des messages et profil client persistant (2.7).
   - Base de connaissances consultée à la demande (2.6).
6. **Lot 5, multimédia** (3 à 4 jours)
   - Transcription audio Groq Whisper avec escalade en cas d'échec (2.11).
   - Lecture d'images avec fournisseurs compatibles vision (2.9).

> [!IMPORTANT]
> Le Lot 2 conditionne les points multi-messages, audio et image : sans traitement asynchrone, chaque appel LLM ou transcription allonge la réponse au webhook Meta et augmente le risque de doublons.

## 4. Décisions retenues

1. **Escalade** : destinataires explicitement autorisés et enregistrés en base (admin, commercial ou autre grade). Le bot se tait et reprend sur réactivation manuelle, ou **automatiquement au bout de 10 h** si aucune réactivation manuelle n'a eu lieu.
2. **Date de commande** : obligatoire. Aucun délai minimum imposé par défaut ; l'admin le règle dans les paramètres.
3. **Base de connaissances** : fichiers Markdown versionnés dans le dépôt.
4. **Transcription audio** : Groq Whisper gratuit.
5. **Mode `/commande`** : ouvert à tout le personnel actif, canal `atelier`, auteur tracé.
6. **Personnel** : conversation libre avec l'assistant sans `/atelier`, aide adaptée au rôle, toute modification soumise à autorisation manuelle.
7. **Moteur par défaut** : l'assistant métier à règles (`whatsapp_rule_assistant_enabled`) est **désactivé par défaut** (activable manuellement par l'admin si besoin).
