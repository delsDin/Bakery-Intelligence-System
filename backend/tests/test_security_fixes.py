"""Tests dédiés validant individuellement chaque faille corrigée et amélioration.

Chaque fonction de test couvre une faille ou amélioration précise : masquage du
PIN livreur, configuration mono-worker production, HMAC fail-closed WhatsApp,
remboursement du crédit portefeuille, anti-force brute PIN, protection TOCTOU
RBAC, envoi WhatsApp non bloquant, authentification WebSocket par premier
message, rate limiting assistant client, validation prix strictement positif,
condition de paiement intégral du parrainage, purge des sessions et pagination.
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from fastapi import BackgroundTasks
import pytest
from starlette.websockets import WebSocketDisconnect

from app.core.config import settings
from app.core.rate_limit import assistant_rate_limiter
from app.models import AssistantPendingAction, AssistantSession, Customer, PendingActionStatus
from app.modules.assistants_whatsapp import actions_service as assistant_actions_service, whatsapp_service


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    """Authentifie un membre du personnel et retourne les en-têtes Bearer."""
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _setup_delivery_order(client, admin_headers: dict[str, str], phone_suffix: str):
    """Prépare un livreur, un produit, un client et une commande livrée assignée."""
    liv_email = f"liv_{phone_suffix}@bakery.com"
    u = client.post(
        "/api/users",
        headers=admin_headers,
        json={"full_name": "Livreur Sec", "email": liv_email, "password": "Password123!", "role_codes": ["livreur"]},
    ).json()
    courier = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"user_id": u["id"], "full_name": "Livreur Sec", "phone": f"+22997{phone_suffix}01"},
    ).json()
    liv_headers = _login_staff(client, liv_email, "Password123!")

    cat = client.post("/api/categories", headers=admin_headers, json={"name": f"Cat {phone_suffix}", "slug": f"cat-{phone_suffix}"}).json()
    prod = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat["id"], "name": f"Prod {phone_suffix}", "slug": f"prod-{phone_suffix}", "base_price": "10000.00"},
    ).json()

    cust_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Cli", "last_name": "Sec", "phone": f"+22997{phone_suffix}02", "password": "Password123!"},
    ).json()["access_token"]
    cust_headers = {"Authorization": f"Bearer {cust_token}"}

    order = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "livraison",
            "items": [{"product_id": prod["id"], "quantity": 1}],
            "delivery": {
                "recipient_name": "Cli Sec",
                "recipient_phone": f"+22997{phone_suffix}02",
                "address": "Rue Test",
                "fee": "1000.00",
            },
        },
    ).json()
    delivery_id = order["delivery"]["id"]
    client.patch(f"/api/deliveries/{delivery_id}", headers=admin_headers, json={"courier_id": courier["id"]})
    # Préparation de la commande jusqu'au statut prête avant le départ en livraison
    for st in ("confirmee", "en_preparation", "prete"):
        client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": st})
    return liv_headers, cust_token, cust_headers, order, delivery_id


def test_f01_courier_endpoints_do_not_expose_delivery_pin(client):
    """F01 : Vérifie que le code PIN client n'est jamais exposé sur le portail livreur."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    liv_headers, _, _, order, delivery_id = _setup_delivery_order(client, admin_headers, "5101")

    # Le client voit son PIN, le livreur ne doit jamais le voir
    assert order["delivery"]["delivery_pin"] is not None
    mine = client.get("/api/deliveries/courier/mine", headers=liv_headers).json()
    assert len(mine) == 1
    assert "delivery_pin" not in mine[0]

    started = client.post(f"/api/deliveries/{delivery_id}/start", headers=liv_headers).json()
    assert "delivery_pin" not in started


def test_f02_production_compose_uses_single_worker_for_ws_consistency():
    """F02 : Vérifie que la configuration production utilise un worker unique cohérent pour WebSocket."""
    compose_path = Path(__file__).resolve().parents[2] / "deployment" / "docker-compose.prod.yml"
    content = compose_path.read_text(encoding="utf-8")
    assert "--workers 1" in content
    assert "--workers 2" not in content


def test_f03_whatsapp_hmac_fails_closed_in_production_without_secret(monkeypatch):
    """F03 : Vérifie que l'absence de secret WhatsApp bloque toute requête en production ou mode actif."""
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", "")
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert whatsapp_service.verify_meta_signature(b"{}", None) is False

    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "WHATSAPP_ENABLED", True)
    assert whatsapp_service.verify_meta_signature(b"{}", None) is False


def test_f04_wallet_credit_refunded_on_order_cancellation(client):
    """F04 : Vérifie que le crédit portefeuille utilisé est restitué si la commande est annulée."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Cakes F04", "slug": "cakes-f04"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Gateau F04", "slug": "gateau-f04", "base_price": "10000.00"},
    ).json()["id"]

    # Parrainage déclenché pour créditer 2000 FCFA sur le portefeuille du parrain
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={"referral_reward_type": "wallet_credit", "referral_reward_value": "2000.00", "referral_min_order_amount": "5000.00"},
    )
    p_tok = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Par", "last_name": "F04", "phone": "+22997540001", "password": "Password123!"},
    ).json()["access_token"]
    p_headers = {"Authorization": f"Bearer {p_tok}"}
    code = client.get("/api/referrals/me", headers=p_headers).json()["referral_code"]

    f_tok = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Fil", "last_name": "F04", "phone": "+22997540002", "password": "Password123!", "referral_code": code},
    ).json()["access_token"]
    f_headers = {"Authorization": f"Bearer {f_tok}"}

    f_order = client.post(
        "/api/orders/customer",
        headers=f_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()
    client.post("/api/payments", headers=admin_headers, json={"order_id": f_order["id"], "amount": "10000.00", "method": "especes"})
    for st in ("confirmee", "en_preparation", "prete", "livree_ou_retiree", "terminee"):
        client.patch(f"/api/orders/{f_order['id']}/status", headers=admin_headers, json={"status": st})

    assert client.get("/api/referrals/wallet/me", headers=p_headers).json()["wallet_balance"] == "2000.00"

    # Le parrain utilise son crédit puis la commande est annulée => crédit restitué à 2000.00
    p_order = client.post(
        "/api/orders/customer",
        headers=p_headers,
        json={"reception_mode": "retrait", "use_wallet_credit": True, "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()
    assert client.get("/api/referrals/wallet/me", headers=p_headers).json()["wallet_balance"] == "0.00"

    client.patch(f"/api/orders/{p_order['id']}/status", headers=admin_headers, json={"status": "annulee"})
    wallet_after = client.get("/api/referrals/wallet/me", headers=p_headers).json()
    assert wallet_after["wallet_balance"] == "2000.00"
    assert wallet_after["transactions"][0]["transaction_type"] == "ajustement"


def test_f05_delivery_pin_confirmation_rate_limited(client):
    """F05 : Vérifie que la confirmation par PIN bloque le force brute après N échecs (429)."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    liv_headers, _, _, order, delivery_id = _setup_delivery_order(client, admin_headers, "5505")
    wrong_pin = "000000" if order["delivery"]["delivery_pin"] != "000000" else "111111"

    for _ in range(settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS):
        assert client.post(f"/api/deliveries/{delivery_id}/confirm", headers=liv_headers, json={"pin": wrong_pin}).status_code == 400

    assert client.post(f"/api/deliveries/{delivery_id}/confirm", headers=liv_headers, json={"pin": wrong_pin}).status_code == 429


def test_f06_staff_assistant_confirm_rechecks_rbac_after_role_revocation(client):
    """F06 : Vérifie la protection TOCTOU lorsque le rôle d'un utilisateur est révoqué avant confirmation."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    temp_admin = client.post(
        "/api/users",
        headers=admin_headers,
        json={"full_name": "Temp Admin", "email": "temp_admin@bakery.com", "password": "Password123!", "role_codes": ["admin"]},
    ).json()
    temp_headers = _login_staff(client, "temp_admin@bakery.com", "Password123!")

    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Cat F06", "slug": "cat-f06"}).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Eclair F06", "slug": "eclair-f06", "base_price": "2000.00"},
    )

    # Temp Admin propose un changement de prix
    prop = client.post(
        "/api/assistant/staff",
        headers=temp_headers,
        json={"question": "Change le prix du Eclair F06 à 2500"},
    ).json()
    action_id = prop["data"]["action_id"]

    # Rétrogradation de Temp Admin vers le rôle production avant confirmation
    client.patch(f"/api/users/{temp_admin['id']}", headers=admin_headers, json={"role_codes": ["production"]})

    # La confirmation doit être refusée (403)
    assert client.post(f"/api/assistant/staff/actions/{action_id}/confirm", headers=temp_headers).status_code == 403


def test_f07_whatsapp_dispatch_uses_background_tasks(client, monkeypatch):
    """F07 : Vérifie que l'envoi HTTP WhatsApp est délégué à BackgroundTasks sans bloquer l'event loop."""
    monkeypatch.setattr(settings, "WHATSAPP_ENABLED", True)
    monkeypatch.setattr(settings, "WHATSAPP_ACCESS_TOKEN", "fake-token")
    monkeypatch.setattr(settings, "WHATSAPP_PHONE_NUMBER_ID", "12345")

    called: list[tuple[str, str]] = []
    monkeypatch.setattr(
        whatsapp_service,
        "dispatch_whatsapp_http",
        lambda phone, message, max_retries=2: (called.append((phone, message)) or True, "wamid.out01", None),
    )

    # Vérification directe avec BackgroundTasks
    bg = BackgroundTasks()
    from app.core.database import get_db

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        cust = Customer(first_name="WA", last_name="Test", phone="+22997570001")
        db.add(cust)
        db.commit()
        db.refresh(cust)

        notif = whatsapp_service.send_whatsapp_message(db=db, customer=cust, message="Bonjour", background_tasks=bg)
        assert notif.status == "en_cours"
        assert len(bg.tasks) == 1
        # Exécution différée de la tâche avec mise à jour du statut final
        bg.tasks[0].func(*bg.tasks[0].args, **bg.tasks[0].kwargs)
        assert called == [("+22997570001", "Bonjour")]
        db.refresh(notif)
        assert notif.status == "envoye"
        assert notif.external_message_id == "wamid.out01"
    finally:
        db.close()


def test_f08_websocket_supports_first_message_auth_without_url_token(client):
    """F08 : Vérifie l'authentification WebSocket par premier message JSON sans jeton dans l'URL."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    _, cust_token, _, order, _ = _setup_delivery_order(client, admin_headers, "5808")

    # Connexion sans ?token=... puis premier message JSON auth valide -> snapshot reçu
    with client.websocket_connect(f"/api/ws/deliveries/{order['id']}") as ws:
        ws.send_json({"type": "auth", "token": cust_token})
        snap = ws.receive_json()
        assert snap["event"] == "snapshot"
        assert snap["order_id"] == order["id"]

    # Premier message JSON avec mauvais jeton -> fermeture 1008
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/api/ws/deliveries/{order['id']}") as ws_bad:
            ws_bad.send_json({"type": "auth", "token": "invalid.jwt.token"})
            ws_bad.receive_json()


def test_f09_public_customer_assistant_rate_limited(client, monkeypatch):
    """F09 : Vérifie la limitation de débit par IP sur l'assistant client public (429)."""
    monkeypatch.setattr(assistant_rate_limiter, "_max_requests", 2)
    headers = {"X-Forwarded-For": "198.51.100.77"}

    assert client.post("/api/assistant/customer", headers=headers, json={"question": "Bonjour"}).status_code == 200
    assert client.post("/api/assistant/customer", headers=headers, json={"question": "Bonjour"}).status_code == 200
    assert client.post("/api/assistant/customer", headers=headers, json={"question": "Bonjour"}).status_code == 429


def test_f10_staff_assistant_rejects_zero_or_negative_product_price(client):
    """F10 : Vérifie que l'assistant personnel refuse un prix nul lors d'une modification produit."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Cat F10", "slug": "cat-f10"}).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Brioche F10", "slug": "brioche-f10", "base_price": "3000.00"},
    )

    resp = client.post(
        "/api/assistant/staff",
        headers=admin_headers,
        json={"question": "Change le prix de Brioche F10 à 0"},
    ).json()
    assert resp["intent"] == "action_validation_error"


def test_f11_referral_reward_not_granted_on_unpaid_completed_order(client):
    """F11 : Vérifie qu'une commande terminée mais impayée ne déclenche pas la récompense parrainage."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Cat F11", "slug": "cat-f11"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Gateau F11", "slug": "gateau-f11", "base_price": "10000.00"},
    ).json()["id"]

    p_tok = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Par", "last_name": "F11", "phone": "+22997610001", "password": "Password123!"},
    ).json()["access_token"]
    p_headers = {"Authorization": f"Bearer {p_tok}"}
    code = client.get("/api/referrals/me", headers=p_headers).json()["referral_code"]

    f_tok = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Fil", "last_name": "F11", "phone": "+22997610002", "password": "Password123!", "referral_code": code},
    ).json()["access_token"]
    f_headers = {"Authorization": f"Bearer {f_tok}"}

    # Commande non payée (balance_due = 10000) passée directement à terminée
    o_id = client.post(
        "/api/orders/customer",
        headers=f_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()["id"]
    for st in ("confirmee", "en_preparation", "prete", "livree_ou_retiree", "terminee"):
        client.patch(f"/api/orders/{o_id}/status", headers=admin_headers, json={"status": st})

    # Aucune récompense attribuée tant que la commande n'est pas réglée
    assert client.get("/api/referrals/wallet/me", headers=p_headers).json()["wallet_balance"] == "0.00"


def test_f12_expired_assistant_records_purged_and_lists_paginated(client):
    """F12 : Vérifie la purge des sessions/actions expirées et la pagination des promotions/ingrédients/zones."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Pagination sur zones, ingrédients et promotions
    for i in range(3):
        client.post("/api/deliveries/zones", headers=admin_headers, json={"name": f"Zone Pag {i}", "fee": "1000.00"})
        client.post(
            "/api/recipes/ingredients",
            headers=admin_headers,
            json={"name": f"Ing Pag {i}", "unit": "kg", "unit_cost": "500.00", "current_stock": "5.000", "min_stock_alert": "1.000"},
        )
        now = datetime.now(timezone.utc)
        client.post(
            "/api/promotions",
            headers=admin_headers,
            json={
                "name": f"Promo Pag {i}",
                "code": f"PAG{i}",
                "discount_type": "fixed",
                "discount_value": "500.00",
                "start_date": (now - timedelta(hours=1)).isoformat(),
                "end_date": (now + timedelta(days=5)).isoformat(),
            },
        )

    assert len(client.get("/api/deliveries/zones?skip=1&limit=1").json()) == 1
    assert len(client.get("/api/recipes/ingredients?skip=1&limit=2", headers=admin_headers).json()) == 2
    assert len(client.get("/api/promotions?skip=1&limit=1").json()) == 1

    # Purge des sessions et actions expirées
    from app.core.database import get_db

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        cust = Customer(first_name="Purge", last_name="Test", phone="+22997620001")
        db.add(cust)
        db.flush()
        past = datetime.now(timezone.utc) - timedelta(hours=2)
        db.add(AssistantSession(customer_id=cust.id, channel="web", state="idle", draft_json="{}", expires_at=past))
        db.add(
            AssistantPendingAction(
                user_id=1,
                action_type="stock_movement",
                summary="Expiree",
                payload_json=json.dumps({}),
                status=PendingActionStatus.PENDING,
                expires_at=past,
            )
        )
        db.commit()

        purged = assistant_actions_service.purge_expired_assistant_records(db)
        assert purged["purged_sessions"] == 1
        assert purged["purged_actions"] == 1
    finally:
        db.close()

