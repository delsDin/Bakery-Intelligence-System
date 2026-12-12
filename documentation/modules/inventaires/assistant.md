# Inventaire complet des fonctionnalités du module Assistant (`assistants_whatsapp`)

Ce document recense de manière exhaustive **l'ensemble des fonctionnalités intégrées** dans le module `backend/app/modules/assistants_whatsapp/` et ses points d'intégration (stockage Cloudflare R2, commandes, catalogue, notifications).

## 1. Ingestion et ergonomie native WhatsApp Cloud API (Meta)

1. **Vérification initiale du webhook Meta** : réponse au défi `hub.mode=subscribe`, `hub.verify_token` et `hub.challenge` (`GET /api/webhooks/whatsapp`).
2. **Authentification HMAC SHA-256 fail closed** : contrôle strict de `X-Hub-Signature-256` avant tout traitement (`verify_meta_signature`), refus automatique si `WHATSAPP_APP_SECRET` est absent en production ou lorsque WhatsApp est actif.
3. **Déduplication idempotente par `wamid`** : clé `in:<wamid>` enregistrée dans `whatsapp_inbound_messages` avec capture de `IntegrityError` sur doublon concurrent.
4. **Agrégation multi-messages (debounce asynchrone)** : regroupement des messages consécutifs envoyés par un client sur une fenêtre configurable (`WHATSAPP_DEBOUNCE_SECONDS`) afin de produire une réponse unique cohérente, avec verrou par client et `SELECT ... FOR UPDATE SKIP LOCKED` sur PostgreSQL.
5. **Création / liaison automatique de fiche client** : normalisation du numéro WhatsApp et création automatique de la fiche `Customer` avec code de parrainage.
6. **Prise en charge complète des types de messages entrants Meta** :
   * `text` : messages texte classiques.
   * `interactive` : clics sur boutons de réponse rapide (`button_reply`) et menus listes (`list_reply`).
   * `button` : clics sur boutons de templates Meta.
   * `location` : partage natif de position GPS WhatsApp (`[GPS:lat,lon]`).
   * `audio` : notes vocales téléchargées et transcrites via Groq Whisper.
   * `image` : photos analysées par LLM Vision et archivées dans le bucket privé R2.
   * `reaction` et `sticker` : ignorés silencieusement sans message d'erreur.
   * Autres formats non supportés : réponse polie indiquant les formats acceptés (ou relais silencieux si handoff humain actif).
7. **Boutons interactifs natifs sortants (`type="interactive"`)** : génération automatique jusqu'à 3 boutons de réponse rapide (titres uniques <= 20 caractères), avec repli automatique en message texte simple si Meta renvoie HTTP 400.
8. **Marquage `status="read"` tardif** : envoi de la double coche bleue (`mark_whatsapp_message_read`) uniquement au moment exact où la réponse est prête à partir, jamais avant.
9. **Envoi de photos produits sur WhatsApp (`type="image"`)** : résolution d'URL publique HTTPS (Cloudflare R2 ou `PUBLIC_BASE_URL`) et envoi jusqu'à 3 photos avec légende.
10. **Envoi de templates approuvés hors fenêtre 24 h** : détection automatique de l'erreur Meta `131047` et bascule transparente vers `WHATSAPP_TEMPLATE_ORDER_UPDATE`.
11. **Suivi des accusés de livraison Meta** : enregistrement du `wamid` sortant sur `Notification.external_message_id` et mise à jour des statuts `sent` (`envoye`), `delivered` (`livre`), `read` (`lu`) et `failed` (`echec`).
12. **Formatage WhatsApp et troncature sécurisée** : conversion automatique du gras Markdown `**texte**` en `*texte*` WhatsApp et découpage sous la limite Meta de 4096 caractères.
13. **Envoi sortant non bloquant** : délégation des appels HTTP Meta dans `BackgroundTasks` avec journalisation dans `Notification`.

## 2. Orchestration 100 % LLM multi-fournisseurs

14. **Support de 4 fournisseurs LLM** : Google Gemini (clé transmise en header `x-goog-api-key`), OpenAI, Anthropic Claude et fournisseur compatible OpenAI personnalisé (`custom`).
15. **Mode 100 % LLM sans moteur à règles client** : suppression de l'ancien fallback métier à règles ; escalade humaine directe lorsque tous les fournisseurs sont indisponibles.
16. **Bascule automatique en cascade** : ordre de priorité configurable en base (`whatsapp_llm_primary_provider`, `whatsapp_llm_fallback_order`, `whatsapp_llm_timeout_seconds`).
17. **Coupe-circuit (Circuit Breaker) par fournisseur** : ouverture après 3 échecs consécutifs, période de refroidissement (cooldown), compteurs d'appels/succès/bascules et réinitialisation manuelle par API (`POST /api/assistant/engine-reset-circuits`). `record_success()` n'est appelé qu'après validation Pydantic et exécution effective (client, staff et vision).
18. **Mode JSON natif et résilience au parsing** :
    * `responseMimeType: "application/json"` sur Gemini.
    * `response_format: {"type": "json_object"}` sur OpenAI/Custom avec repli automatique si le serveur renvoie HTTP 400.
    * Suppression des blocs `<think>...</think>`, extraction JSON tolérante, validation Pydantic (`LLMStructuredOutput`, `LLMCartItem`, `LLMStaffStructuredOutput`) tolérant les champs `null`.
19. **Catalogue d'actions structurées LLM client (25 actions)** : `chat`, `upsert_order`, `set_cart`, `add_to_cart`, `remove_from_cart`, `start_custom_order`, `set_customization`, `set_delivery`, `set_requested_date`, `set_address`, `set_customer_name`, `set_phone`, `apply_promo`, `set_custom_message`, `confirm_order`, `cancel_order`, `send_product_photo`, `consult_knowledge`, `remember_preference`, `query_catalog`, `query_promos`, `query_delivery`, `query_orders`, `query_loyalty`, `pay_order`, `escalate_human`.
20. **Prompt système dynamique enrichi sans N+1 SQL** :
    * Chargement groupé des `ProductOption` en une seule requête SQL.
    * Injection de la date et l'heure locales Bénin (`Africa/Porto-Novo`).
    * Catalogue disponible (prix, options, délais de préparation par produit) et liste des produits momentanément indisponibles (rupture).
    * Zones de livraison et tarifs actifs.
    * Promotions actives détaillées (taux/montant de réduction, code, date de fin).
    * Informations pratiques de l'atelier (horaires, adresse, téléphone, créneaux, jours fermés, moyens de paiement acceptés).
    * Titres de la base de connaissances consultables à la demande.
    * Profil mémorisé du client et état détaillé de la commande en cours (étape, panier, mode, date, créneau, zone, frais, adresse, nom, téléphone, promo, message personnalisé).
21. **Règles de cadrage externalisées et mises en cache** : chargement dynamique par `mtime` de `prompts/regles_assistant.md` et `prompts/regles_assistant_personnel.md`.
22. **Rattrapage anti-désynchronisation** : correction automatique si le LLM répond `action="chat"` alors que le client envoie un lien Maps, confirme une localisation ou choisit retrait/livraison pendant une commande active.

## 3. Parcours de commande conversationnel et créations sur mesure

23. **Extraction multi-champs en un seul message (`upsert_order` / One-Shot)** : un message complet (ex. produits + livraison + date/heure + adresse + téléphone + nom + promo + options) remplit tous les champs en une seule passe et avance directement à la première donnée réellement manquante (ou au récapitulatif final).
24. **Machine à états complète de commande** : `collecting_customization`, `collecting_delivery`, `collecting_date`, `collecting_address` (avec sous-étape de confirmation d'adresse extraite), `collecting_customer_name`, `collecting_phone`, `awaiting_confirmation`.
25. **Gestion du panier multi-produits** : création, ajout, suppression, correction de quantité en cours de commande, recalcul temps réel du sous-total et des suppléments d'options.
26. **Personnalisation par `ProductOption`** : proposition automatique des options si un produit du panier est personnalisable, prise en charge prioritaire des options contenant `"sans"` (ex. *"Sans gluten"*, *"Sans sucre"*) avant le saut d'étape, et saisie d'un message personnalisé sur gâteau.
27. **Date et heure en fuseau local Bénin (`Africa/Porto-Novo`, UTC+1)** : compréhension du langage naturel français (*"demain 14h"*, *"après-demain matin"*, *"samedi midi"*, *"dans 3 jours"*, *"15/12 à 16h"*, *"le 20"*, ISO), gestion sûre des fins de mois, contrôle des jours/dates de fermeture et respect optionnel du délai minimum (`whatsapp_enforce_min_delay`).
28. **Renouvellement glissant de session** : prolongation automatique de `expires_at` (+30 min) à chaque interaction client.
29. **Protection contre les erreurs de saisie courantes** :
    * Annulation / confirmation sur mots entiers uniquement (`Menontin` n'annule pas, `Dantokpa` ne confirme pas).
    * Protection de `"Non"` contextuel sur personnalisation, adresse proposée et téléphone (n'annule plus la commande).
    * Protection contre la confusion heure/quantité en `awaiting_confirmation` (`"Finalement à 16h"` ne modifie plus la quantité à 16).
    * Protection du nom réel d'un client déjà connu lors d'une commande pour un tiers.
    * Gestion propre des exceptions `HTTPException` sur `order_service.create_order`.
30. **Application de code promotionnel** : prise en compte d'un code promo en cours ou avant confirmation.
31. **Mention explicite des frais de livraison** : affichage du tarif de la zone reconnue ou de la mention *"frais de livraison à confirmer par l'atelier"* si la zone n'est pas reconnue.
32. **Commandes sur mesure hors catalogue (`start_custom_order`)** :
    * Création d'une ligne `OrderItem` sans `product_id` (`prix sur devis`, 0 FCFA initial) avec spécifications détaillées.
    * Archivage automatique de la photo modèle envoyée par le client dans Cloudflare R2 (`bakery-private/custom_orders/{customer_id}/{uuid}.{ext}`), mémorisation temporaire 2 h et rattachement sur `OrderItem.reference_image_url`.
    * Alerte immédiate envoyée à l'atelier dès l'enregistrement de la commande avec le récapitulatif et le lien de la photo modèle.
33. **Suggestion de paiement post-commande** : proposition directe du règlement Mobile Money ou espèces dès confirmation d'une commande standard, et enregistrement automatique des produits commandés dans la mémoire client.

## 4. Localisation, liens cartographiques et adresses habituelles

34. **Réutilisation des adresses habituelles (`CustomerAddress`)** : proposition de la dernière adresse enregistrée du client avec confirmation rapide et sauvegarde des nouvelles adresses validées.
35. **Détection des adresses trop vagues** : demande de précision (quartier + repère ou localisation GPS) si le client donne un texte trop court ou générique.
36. **Extraction et résolution sécurisée anti-SSRF de liens cartographiques** :
    * Liste blanche stricte d'hôtes : Google Maps (`maps.app.goo.gl`, `goo.gl`, `g.co`, `share.google`, `maps.google.com/.fr/.bj`, `google.com/.fr/.bj`), OpenStreetMap (`openstreetmap.org`, `osm.org`), Apple Maps (`maps.apple.com`), Waze (`waze.com`).
    * Contournement sécurisé de la redirection `consent.google.com` via son paramètre `continue`.
    * Extraction des coordonnées sur tous les formats (`!3d..!4d..`, `@lat,lon`, `/maps/search/lat,+lon`, `/maps/place/lat,+lon`, `?q=lat,+lon`, `#map=zoom/lat/lon`).
    * Résolution automatique **avant appel LLM** même lorsque le lien est noyé au milieu d'un long message et sans commande active.
37. **Géocodage inverse OpenStreetMap Nominatim** :
    * Enrichissement en français (rue, quartier, arrondissement, ville) des liens cartographiques ET des positions GPS natives WhatsApp (`[GPS:lat,lon]`).
    * Cache mémoire borné (512 entrées arrondies à 4 décimales) et limitation polie à 1 requête/seconde.
38. **Confirmation avant enregistrement d'une adresse extraite** : l'assistant affiche l'adresse et les coordonnées GPS extraites d'un lien et attend l'accord (`Oui` / `Non`) du client avant de les enregistrer sur la commande.

## 5. Multimédia (Audio Groq Whisper et Vision multimodale)

39. **Téléchargement sécurisé des médias Meta Graph API** : contrôle strict des types MIME autorisés (audio et image) et de la taille maximale (`WHATSAPP_MAX_MEDIA_SIZE_MB`).
40. **Transcription des notes vocales via Groq Whisper** :
    * Support des formats `ogg/opus`, `mp3`, `m4a`, `aac`, `wav`, `webm`, `amr`.
    * Glossaire vocal externalisé et mis en cache (`prompts/glossaire_whisper.md`) pour reconnaître fidèlement les noms de pâtisseries et quartiers locaux.
    * Escalade humaine automatique en cas d'échec de téléchargement ou de transcription.
41. **Lecture multimodale d'images (Vision LLM)** :
    * Filtrage automatique sur les fournisseurs compatibles vision (`provider_supports_vision`, `CUSTOM_LLM_SUPPORTS_VISION`).
    * Analyse de gâteaux d'inspiration (avec proposition directe de commande sur mesure) et archivage automatique dans `bakery-private`.
    * Règle de sécurité absolue : jamais de validation automatique d'un paiement à partir d'une capture d'écran (escalade humaine obligatoire).

## 6. Opérations client après-commande et renseignement

42. **Suivi des commandes client** : consultation des dernières commandes avec statut, montant et solde restant.
43. **Initiation de paiement Mobile Money** : déclenchement de paiement pour une commande impayée avec lien de règlement (`checkout_url`).
44. **Rappel sécurisé du code PIN de livraison** : détection stricte par frontières de mots (`\bpin\b`, `"code de livraison"`) évitant les faux positifs (*"topping"*, *"lapin"*, *"sapin"*).
45. **Annulation de commande avant préparation** : garde-fou distinguant une simple question politique (*"Comment annuler..."*) d'une demande explicite d'annulation, autorisée uniquement pour les statuts `NEW` et `CONFIRMED`.
46. **Fidélité, parrainage et portefeuille** : consultation du code de parrainage personnel, du nombre de filleuls et du crédit portefeuille disponible.
47. **Recherche par budget** : suggestion des produits disponibles respectant un plafond en FCFA.
48. **Soumission d'avis produit** : enregistrement d'une note (1 à 5) et d'un commentaire sur un produit commandé.
49. **Envoi de photo produit à la demande (`send_product_photo`)** : recherche du produit demandé et envoi de sa photo catalogue sur WhatsApp.
50. **Questions annexes sans interrompre une commande** : réponse aux questions catalogue, promotions, horaires ou livraison pendant une commande en cours, suivie d'un rappel automatique de l'étape en attente.

## 7. Mémoire client, base de connaissances et conformité RGPD

51. **Historique conversationnel persistant** : stockage des échanges dans `assistant_conversation_messages` avec fenêtre glissante de 18 messages et fusion automatique des tours consécutifs de même rôle.
52. **Mémoire long terme par client (`Customer.preferences`)** : mémorisation via `remember_preference` dans 5 catégories (`allergy`, `favorite_product`, `important_date`, `tone`, `note`).
53. **Sécurité alimentaire sur les allergies** : aucune limite de troncature sur la catégorie `allergy` (toutes les allergies sont conservées et systématiquement injectées dans le prompt système).
54. **Base de connaissances Markdown à la demande (`knowledge/*.md`)** :
    * 4 fiches métier : allergènes et ingrédients, atelier et événements, conservation et dégustation, politique de commande/acompte/annulation.
    * Recherche par score sur mots-clés/titre/corps (protégée contre les résultats vides) et synthèse conversationnelle naturelle par le LLM sans jamais recracher les fiches brutes.
55. **Droit à l'effacement RGPD complet** (`DELETE /api/assistant/conversations/{customer_id}`) : suppression en une opération des messages, préférences, sessions brouillons, adresses client, handoffs humains et file entrante WhatsApp, avec journalisation `AuditLog`.
56. **Purge périodique** : nettoyage des sessions/actions expirées (`purge_expired_assistant_records`) et des vieux messages de conversation (`purge_old_conversation_messages`, rétention 90 jours par défaut).

## 8. Escalade humaine et boîte de réception back-office

57. **Registre des destinataires d'escalade (`AssistantEscalationRecipient`)** : CRUD complet par l'administrateur avec choix par personne des canaux (`notify_whatsapp`, `notify_in_app`, `is_active`).
58. **Prise en charge humaine (`AssistantHumanHandoff`)** :
    * Activation sur demande client, échec LLM, échec audio/image ou pause manuelle depuis le dashboard.
    * Envoi d'un seul message doux d'attente au client puis silence total du bot si le client persiste (respecté aussi sur les audios, images et médias non supportés).
    * Relais continu des nouveaux messages clients vers le personnel désigné.
    * Reprise automatique du bot après délai configurable (10 h par défaut) ou réactivation manuelle immédiate.
59. **Filet de sécurité anti-escalade silencieuse** : si aucun destinataire n'est configuré en base, création automatique d'une alerte `IN_APP` vers les administrateurs actifs.
60. **Boîte de réception humaine sur l'API admin** (restreinte `admin` / `commercial`) :
    * `GET /api/assistant/conversations` : liste paginée SQL des conversations récentes avec indicateur `handoff_active`.
    * `GET /api/assistant/conversations/{customer_id}` : lecture du fil complet.
    * `GET /api/assistant/handoffs` : liste des prises en charge actives.
    * `POST /api/assistant/handoffs/{customer_id}/pause` : prise de contrôle manuelle.
    * `POST /api/assistant/handoffs/{customer_id}/reply` : réponse directe au client sur WhatsApp, automatiquement enregistrée dans l'historique conversationnel et dans `AuditLog`.
    * `POST /api/assistant/handoffs/{customer_id}/resume` : restitution de la conversation à l'assistant IA.

## 9. Assistant personnel interne (WhatsApp libre, `/atelier` et `/commande`)

61. **Reconnaissance automatique du personnel par numéro WhatsApp** : routage vers l'assistant personnel sans préfixe obligatoire (conversation naturelle LLM filtrée par grade RBAC), ou par préfixe `/atelier` / `/staff`.
62. **Commandes opérationnelles par grade RBAC** :
    * **Livreur** : `mes livraisons`, `démarrer livraison #<id>`, `livrer #<id> pin <6 chiffres>` (avec protection anti-brute-force `login_rate_limiter.check` + `record_failure`).
    * **Production** : `planning du jour [AAAA-MM-JJ]`, `mes fournées`, `démarrer fournée #<id>`, `terminer fournée #<id>`, `commandes à préparer`, `générer planning [AAAA-MM-JJ]`.
    * **Commercial** : `commandes en attente`, `détail CMD-...`, `client <nom ou tél>` (recherche SQL sans plafond), `segmentation RFM`, `performance promotions`, `escalades`, `repondre <tél> <message>`, `rendre <tél>` (avec support des numéros locaux par suffixe 8 chiffres, contrôle RBAC, historisation et `AuditLog`).
    * **Stocks et finances** : `alertes stock`, `achats ingrédients prévus`, `chiffre d'affaires du mois`, `encaissements du jour`, `dépenses du mois` (strictement masqué au rôle `commercial`), `impayés`, `précision prévisions`, prévisions de ventes (protégées par RBAC).
    * **Administrateur** : `santé système`, `statut assistant`, `activer ia`, `désactiver ia`, `utiliser llm <provider>`.
63. **Double sécurité sur les écritures critiques (`AssistantPendingAction`)** : proposition préalable puis validation manuelle obligatoire (`confirmer <id>` / `annuler <id>` sur WhatsApp ou via API), expiration 15 min, verrou SQL `FOR UPDATE` et revérification RBAC au moment d'exécuter (changement de statut commande, mouvement de stock, modification de prix produit).
64. **Mode `/commande` ... `/fin` ouvert à tout le personnel actif** : saisie d'une commande au nom d'un client final directement depuis WhatsApp, avec traçabilité `created_by_user_id`, canal `atelier` pré-marqué et journalisation `AuditLog`.
65. **Alignement API web personnel** : `POST /api/assistant/staff` exécute les commandes par grade avec masquage des codes PIN 6 chiffres dans `AuditLog`.

## 10. Administration à chaud, persistance cloud et outils de test

66. **Édition à chaud des prompts et fiches de connaissances** (`GET /api/assistant/files`, `PUT /api/assistant/files/{kind}/{filename}`) : réservé à l'administrateur, validation stricte anti path-traversal (`^[a-z0-9_]+\.md$`) et journalisation `AuditLog`.
67. **Persistance cloud Cloudflare R2 (`bakery-private`)** : miroir automatique des fichiers `.md` édités vers `assistant_files/{kind}/{filename}` et resynchronisation automatique au démarrage de FastAPI (`sync_assistant_files_from_r2`).
68. **Sécurité anti-injection de prompt** : règles anti-injection explicites et isolation du nom client, de la mémoire client et des adresses extraites par balises `<customer_profile>`, `<customer_memory>`, `<extracted_location>`.
69. **Simulateur CLI interactif local** (`backend/scripts/chat_assistant_cli.py`) : test complet en local du pipeline webhook (texte, `/gps`, `/image`, `/audio`, `/commande`, `/fin`, `/status`, `/reset`).
70. **Couverture de tests automatisés** : 11 fichiers de tests dédiés dans `backend/tests/assistants_whatsapp/` + tests Cloudflare R2 dans `backend/tests/core/test_cloudflare_r2_storage.py`, validés en continu par GitHub Actions (`uv lock --check`, `ruff`, `pyright`, `alembic`, `pytest`).

