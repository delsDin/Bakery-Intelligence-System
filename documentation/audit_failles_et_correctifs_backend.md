# Registre des failles de sécurité et améliorations du Backend

**Objet :** Recensement détaillé des 20 failles de sécurité, risques production et améliorations fonctionnelles identifiés lors des deux passes d'audit complet du backend, avec suivi de correction et de test dédié pour chaque point.

## 1. Failles critiques

* [x] **F01 : Fuite du code PIN de livraison vers le livreur** : `GET /api/deliveries/courier/mine` renvoyait `DeliveryOut` contenant `delivery_pin`, permettant au livreur de lire le code censé être détenu uniquement par le client. Correctif : schéma `CourierDeliveryOut` excluant `delivery_pin` sur les routes livreur (`/courier/mine`, `/start`, `/confirm`). Validé par `test_f01_courier_endpoints_do_not_expose_delivery_pin`.
* [x] **F02 : Incompatibilité WebSocket et rate limiter avec plusieurs workers Uvicorn** : `docker-compose.prod.yml` lançait 2 processus Uvicorn alors que `tracking_hub` et `login_rate_limiter` sont en mémoire locale par processus. Correctif : passage à 1 worker asynchrone sur le VPS cible pour garantir la diffusion temps réel et la cohérence du rate limiting. Validé par `test_f02_production_compose_uses_single_worker_for_ws_consistency`.
* [x] **F03 : Contournement HMAC WhatsApp si le secret est absent** : `verify_meta_signature` renvoyait `True` quand `WHATSAPP_APP_SECRET` était vide. Correctif : politique *fail closed* refusant toute requête non signée en `production` ou lorsque `WHATSAPP_ENABLED=true`. Validé par `test_f03_whatsapp_hmac_fails_closed_in_production_without_secret`.
* [x] **F04 : Perte du crédit portefeuille lors d'une annulation ou d'un refus de commande** : `wallet_credit_used` débité à la création n'était pas restitué si la commande passait à `annulee` ou `refusee`. Correctif : remboursement atomique sur `customer.wallet_balance` avec écriture `WalletTransaction(ADJUSTMENT)`. Validé par `test_f04_wallet_credit_refunded_on_order_cancellation`.

## 2. Failles élevées

* [x] **F05 : Absence de protection anti-force brute et comparaison non temps constant sur le PIN** : `POST /api/deliveries/{delivery_id}/confirm` utilisait `!=` sans limitation d'essais. Correctif : `hmac.compare_digest` et rate limiting dédié par livraison (`429 Too Many Requests`). Validé par `test_f05_delivery_pin_confirmation_rate_limited`.
* [x] **F06 : Faille TOCTOU sur la confirmation d'action de l'assistant personnel** : `confirm_staff_action` ne revérifiait pas que l'utilisateur détenait toujours les rôles RBAC requis au moment de la confirmation. Correctif : revérification stricte des rôles à l'exécution (`403` si révoqué entre-temps). Validé par `test_f06_staff_assistant_confirm_rechecks_rbac_after_role_revocation`.
* [x] **F07 : Appel HTTP synchrone bloquant dans le webhook WhatsApp asynchrone** : `urlopen` bloquait la boucle asyncio. Correctif : déport de l'envoi HTTP sortant dans `BackgroundTasks` FastAPI. Validé par `test_f07_whatsapp_dispatch_uses_background_tasks`.
* [x] **F08 : Jeton JWT transmis uniquement dans l'URL WebSocket** : risque d'exposition dans les journaux proxy. Correctif : prise en charge de l'authentification WebSocket par premier message JSON (`{"type": "auth", "token": "..."}`) en complément du paramètre optionnel, sans obliger le jeton dans l'URL. Validé par `test_f08_websocket_supports_first_message_auth_without_url_token`.

## 3. Améliorations fonctionnelles et robustesse

* [x] **F09 : Absence de rate limiting sur l'assistant client public** : ajout d'une limitation de débit par IP sur `POST /api/assistant/customer` (`429` en cas d'abus). Validé par `test_f09_public_customer_assistant_rate_limited`.
* [x] **F10 : Validation du prix strictement positif dans l'assistant personnel** : rejet explicite d'un prix nul ou négatif (`<= 0`) lors d'une demande de modification de prix produit via l'assistant. Validé par `test_f10_staff_assistant_rejects_zero_or_negative_product_price`.
* [x] **F11 : Condition de paiement intégral avant récompense de parrainage** : vérification que `order.balance_due == 0` avant de créditer ou récompenser le parrain à la finalisation de la commande du filleul. Validé par `test_f11_referral_reward_not_granted_on_unpaid_completed_order`.
* [x] **F12 : Purge des sessions/actions expirées et pagination complète** : fonction de purge automatique des lignes expirées dans `assistant_sessions` et `assistant_pending_actions` (appelée par le script batch périodique), et ajout de la pagination (`skip`, `limit`) sur `GET /api/promotions`, `GET /api/recipes/ingredients` et `GET /api/deliveries/zones`. Validé par `test_f12_expired_assistant_records_purged_and_lists_paginated`.

## 4. Durcissement production et robustesse HTTP (seconde passe)

* [x] **P01 : Initialisation production des rôles et du compte administrateur** : ajout d'un point d'entrée CLI `python -m app.seed` idempotent et intégration automatique dans `deployment/docker-compose.prod.yml` après `alembic upgrade head`. Validé par `test_p01_seed_idempotence_and_prod_compose`.
* [x] **P02 : Protection contre l'auto verrouillage administrateur** : `PATCH /api/users/{user_id}` interdit désormais à l'administrateur connecté de se désactiver (`is_active=false`) ou de retirer son propre rôle `admin` (`400 Bad Request`). Validé par `test_p02_admin_cannot_self_lockout`.
* [x] **P03 : Validation stricte des URL d'images contre les schémas dangereux** : validation Pydantic (`validate_safe_image_url`) sur produits, promotions et preuves de livraison rejetant `javascript:`, `data:` et traversées de chemin (`422`), n'acceptant que `/media/...` et `https://` (plus `http://` hors production). Validé par `test_p03_reject_unsafe_image_urls_and_accept_safe_ones`.
* [x] **P04 : Exécution du conteneur backend sous utilisateur non root** : création de `appuser` dans `backend/Dockerfile`, attribution des droits sur `/app` et `/app/media`, puis bascule vers `USER appuser` avant `CMD`. Validé par `test_p04_container_runs_as_non_root_user`.
* [x] **P05 : Réponse 409 Conflict sur doublons lors des mises à jour PATCH** : contrôle préalable d'unicité sur les endpoints `PATCH` de zones de livraison, livreurs (téléphone et `user_id` + contrôle 404), fournisseurs, ingrédients et e-mails clients (`/me` et `/{customer_id}`). Validé par `test_p05_patch_duplicate_conflicts_return_409`.
* [x] **P06 : Endpoint dédié de téléversement de preuve photo pour les livreurs** : ajout du dossier autorisé `proofs` et de `POST /api/media/delivery-proof` accessible aux rôles `livreur` et `admin` (avec journalisation d'audit), sans ouvrir `POST /api/media/upload` aux livreurs. Validé par `test_p06_courier_can_upload_delivery_proof_only`.
* [x] **P07 : Blocage des modifications de paiement sur commande annulée ou refusée** : `PATCH /api/payments/{payment_id}` refuse (`400 Bad Request`) toute transition de statut si la commande associée est `annulee` ou `refusee`. Validé par `test_p07_cannot_update_payment_on_cancelled_order`.
* [x] **P08 : Mise en cache immuable des médias WebP** : le middleware HTTP ajoute `Cache-Control: public, max-age=31536000, immutable` sur les réponses `200` servies sous `/media/`. Validé par `test_p08_media_responses_have_immutable_cache_control`.

