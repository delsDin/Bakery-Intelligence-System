"""Tests automatisés de la commande conversationnelle, des actions staff et de WhatsApp.

Couvre :
1. Le parcours de commande conversationnelle client (authentification, retrait,
   livraison avec zone, confirmation, annulation).
2. Les actions proposées puis confirmées ou annulées par le personnel (statut
   commande, mouvement de stock, modification de prix, isolation d'auteur et RBAC).
3. Les webhooks WhatsApp Cloud API (défi GET, signature HMAC SHA-256, création
   automatique du client et commande complète en canal whatsapp).
"""

import hashlib
import hmac
import json
import secrets

from app.core.config import settings


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    """Authentifie un membre du personnel et retourne les en-têtes Bearer."""
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _wa_payload(phone: str, name: str, text: str) -> dict:
    """Construit une charge utile conforme au format webhook Meta Cloud API."""
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "123456",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "contacts": [{"wa_id": phone, "profile": {"name": name}}],
                            "messages": [
                                {
                                    "from": phone,
                                    "id": f"wamid.{secrets.token_hex(6)}",
                                    "type": "text",
                                    "text": {"body": text},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


def _sign_body(raw_body: bytes, secret: str) -> str:
    """Calcule l'en-tête X-Hub-Signature-256 pour un webhook Meta."""
    return "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def test_conversational_customer_ordering_and_staff_actions(client):
    """Valide la commande par discussion client et le cycle proposer/confirmer du personnel."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Création d'un commercial pour tester l'isolation d'auteur et le RBAC
    client.post(
        "/api/users",
        headers=admin_headers,
        json={"full_name": "Comm Action", "email": "comm_act@bakery.com", "password": "Password123!", "role_codes": ["commercial"]},
    )
    comm_headers = _login_staff(client, "comm_act@bakery.com", "Password123!")

    # Catalogue, ingrédient et zone de livraison
    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Gateaux", "slug": "gateaux-conv"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Fraisier", "slug": "fraisier-conv", "base_price": "15000.00"},
    ).json()["id"]
    ing_id = client.post(
        "/api/recipes/ingredients",
        headers=admin_headers,
        json={"name": "Farine", "unit": "kg", "unit_cost": "1000.00", "current_stock": "3.000", "min_stock_alert": "1.000"},
    ).json()["id"]
    client.post(
        "/api/deliveries/zones",
        headers=admin_headers,
        json={"name": "Akpakpa", "fee": "2000.00", "estimated_minutes": 35},
    )

    # Visiteur non connecté tentant de commander -> demande connexion
    anon = client.post("/api/assistant/customer", json={"question": "Je veux commander 2 Fraisier"}).json()
    assert anon["intent"] == "order_auth_required"

    # Client connecté : parcours complet avec livraison Akpakpa
    cust_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Sonia", "last_name": "Kassa", "phone": "+22997707070", "password": "Password123!"},
    ).json()["access_token"]
    cust_headers = {"Authorization": f"Bearer {cust_token}"}

    s1 = client.post("/api/assistant/customer", headers=cust_headers, json={"question": "Je veux commander 2 Fraisier"}).json()
    assert s1["intent"] == "order_collecting_delivery"
    assert s1["data"]["subtotal"] == 30000.0

    s2 = client.post("/api/assistant/customer", headers=cust_headers, json={"question": "Livraison à Akpakpa Rue 10"}).json()
    assert s2["intent"] == "order_awaiting_confirmation"
    assert s2["data"]["delivery_fee"] == 2000.0
    assert s2["data"]["total_amount"] == 32000.0

    s3 = client.post("/api/assistant/customer", headers=cust_headers, json={"question": "Oui, je confirme"}).json()
    assert s3["intent"] == "order_created"
    order_ref = s3["data"]["reference"]
    order_id = s3["data"]["order_id"]
    assert s3["data"]["delivery_pin"] is not None

    # Parcours d'annulation d'un brouillon
    client.post("/api/assistant/customer", headers=cust_headers, json={"question": "Je veux commander 1 Fraisier"})
    cancel_draft = client.post("/api/assistant/customer", headers=cust_headers, json={"question": "Annuler"}).json()
    assert cancel_draft["intent"] == "order_draft_cancelled"

    # Assistant personnel : proposition de changement de statut de commande
    prop_status = client.post(
        "/api/assistant/staff",
        headers=admin_headers,
        json={"question": f"Passe la commande {order_ref} en confirmee"},
    ).json()
    assert prop_status["intent"] == "action_proposed"
    action_id = prop_status["data"]["action_id"]

    # Avant confirmation, le statut en base reste 'nouvelle'
    assert client.get(f"/api/orders/{order_id}", headers=admin_headers).json()["status"] == "nouvelle"
    assert len(client.get("/api/assistant/staff/actions", headers=admin_headers).json()) == 1

    # Un autre utilisateur ne peut pas confirmer cette action (403)
    assert client.post(f"/api/assistant/staff/actions/{action_id}/confirm", headers=comm_headers).status_code == 403

    # Confirmation par l'auteur -> statut mis à jour, double confirmation refusée (400)
    conf = client.post(f"/api/assistant/staff/actions/{action_id}/confirm", headers=admin_headers)
    assert conf.status_code == 200
    assert client.get(f"/api/orders/{order_id}", headers=admin_headers).json()["status"] == "confirmee"
    assert client.post(f"/api/assistant/staff/actions/{action_id}/confirm", headers=admin_headers).status_code == 400

    # Proposition et confirmation d'un mouvement de stock (+5 kg farine -> 8.000 kg)
    prop_stock = client.post(
        "/api/assistant/staff",
        headers=admin_headers,
        json={"question": "Ajoute 5 kg de Farine en stock"},
    ).json()
    assert prop_stock["intent"] == "action_proposed"
    assert client.post(f"/api/assistant/staff/actions/{prop_stock['data']['action_id']}/confirm", headers=admin_headers).status_code == 200
    ings = client.get("/api/recipes/ingredients", headers=admin_headers).json()
    assert next(i for i in ings if i["id"] == ing_id)["current_stock"] == "8.000"

    # Modification de prix : commercial interdit, admin propose puis annule puis confirme
    assert (
        client.post(
            "/api/assistant/staff",
            headers=comm_headers,
            json={"question": "Change le prix du Fraisier à 17500"},
        ).json()["intent"]
        == "forbidden"
    )
    prop_price = client.post(
        "/api/assistant/staff",
        headers=admin_headers,
        json={"question": "Change le prix du Fraisier à 17500"},
    ).json()
    assert prop_price["intent"] == "action_proposed"
    assert client.post(f"/api/assistant/staff/actions/{prop_price['data']['action_id']}/cancel", headers=admin_headers).status_code == 200
    assert client.get(f"/api/products/{prod_id}").json()["base_price"] == "15000.00"

    prop_price2 = client.post(
        "/api/assistant/staff",
        headers=admin_headers,
        json={"question": "Change le prix du Fraisier à 17500"},
    ).json()
    assert client.post(f"/api/assistant/staff/actions/{prop_price2['data']['action_id']}/confirm", headers=admin_headers).status_code == 200
    assert client.get(f"/api/products/{prod_id}").json()["base_price"] == "17500.00"


def test_whatsapp_webhook_verification_hmac_and_full_order(client, monkeypatch):
    """Valide le webhook WhatsApp (GET défi, HMAC SHA-256 et commande complète canal whatsapp)."""
    monkeypatch.setattr(settings, "WHATSAPP_VERIFY_TOKEN", "secret-verify-token")
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", "meta-app-secret-key")

    from tests.assistants_whatsapp._llm_test_helpers import enable_mocked_llm_passthrough

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    enable_mocked_llm_passthrough(client, admin_headers, monkeypatch)
    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Cakes", "slug": "cakes-wa"}).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Brownie", "slug": "brownie-wa", "base_price": "4500.00"},
    )

    # 1. Défi GET Meta : bon jeton -> 200, mauvais jeton -> 403
    ok_verify = client.get("/api/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=secret-verify-token&hub.challenge=987654")
    assert ok_verify.status_code == 200
    assert ok_verify.text == "987654"
    assert client.get("/api/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=wrong&hub.challenge=1").status_code == 403

    # 2. Signature HMAC invalide ou absente -> 403
    raw = json.dumps(_wa_payload("22997909090", "Moussa Diop", "Bonjour")).encode("utf-8")
    assert client.post("/api/webhooks/whatsapp", content=raw, headers={"Content-Type": "application/json"}).status_code == 403
    assert (
        client.post(
            "/api/webhooks/whatsapp",
            content=raw,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": "sha256=invalide"},
        ).status_code
        == 403
    )

    # 3. Commande complète par messages WhatsApp signés
    def send_wa(text: str) -> dict:
        body = json.dumps(_wa_payload("22997909090", "Moussa Diop", text)).encode("utf-8")
        sig = _sign_body(body, "meta-app-secret-key")
        resp = client.post(
            "/api/webhooks/whatsapp",
            content=body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
        )
        assert resp.status_code == 200
        return resp.json()["replies"][0]

    r1 = send_wa("Je voudrais commander deux Brownie")
    assert r1["intent"] == "order_collecting_delivery"
    assert r1["data"]["subtotal"] == 9000.0

    r2 = send_wa("Une livraison")
    assert r2["intent"] == "order_collecting_date"

    r2_date = send_wa("Demain 14h")
    assert r2_date["intent"] == "order_collecting_address"

    r3 = send_wa("Cotonou Fidjrosse Rue 12")
    assert r3["intent"] == "order_collecting_customer_name"

    r4 = send_wa("Moussa Diop")
    assert r4["intent"] == "order_collecting_phone"

    r5 = send_wa("+22997909091")
    assert r5["intent"] == "order_awaiting_confirmation"
    assert r5["data"]["total_amount"] == 9000.0
    assert r5["data"]["address"] == "Cotonou Fidjrosse Rue 12"
    assert r5["data"]["recipient_name"] == "Moussa Diop"
    assert r5["data"]["contact_phone"] == "+22997909091"

    # Correction de la quantité avant confirmation finale
    r6 = send_wa("3 Brownie")
    assert r6["intent"] == "order_awaiting_confirmation"
    assert r6["data"]["total_amount"] == 13500.0

    r7 = send_wa("Oui")
    assert r7["intent"] == "order_created"
    assert r7["data"]["channel"] == "whatsapp"

    # Vérifie que la commande WhatsApp apparaît bien dans le back-office avec les coordonnées collectées
    wa_orders = client.get("/api/orders?channel=whatsapp", headers=admin_headers).json()
    assert len(wa_orders) == 1
    assert wa_orders[0]["total_amount"] == "13500.00"
    assert wa_orders[0]["delivery"]["address"] == "Cotonou Fidjrosse Rue 12"
    assert wa_orders[0]["delivery"]["recipient_name"] == "Moussa Diop"
    assert wa_orders[0]["delivery"]["recipient_phone"] == "+22997909091"


def test_whatsapp_staff_assistant_routing_rbac_and_action_confirm(client, monkeypatch):
    """Vérifie l'accès personnel (/atelier, /staff) sur WhatsApp, l'isolation RBAC et la confirmation d'action."""
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", "meta-staff-secret")

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Création d'un compte admin avec téléphone + un livreur (non autorisé à l'assistant staff)
    staff_admin_resp = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Chef Atelier",
            "email": "chef.wa@bakery-atelier.com",
            "phone": "+22997111111",
            "password": "Password123!",
            "role_codes": ["admin"],
        },
    )
    assert staff_admin_resp.status_code == 201
    livreur_resp = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Livreur Test",
            "email": "livreur.wa@bakery-atelier.com",
            "phone": "+22997222222",
            "password": "Password123!",
            "role_codes": ["livreur"],
        },
    )
    assert livreur_resp.status_code == 201

    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Cakes Staff", "slug": "cakes-staff"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Brownie", "slug": "brownie-staff-wa", "base_price": "4500.00"},
    ).json()["id"]

    def send_from(phone: str, text: str) -> dict:
        body = json.dumps(_wa_payload(phone, "User", text)).encode("utf-8")
        sig = _sign_body(body, "meta-staff-secret")
        resp = client.post(
            "/api/webhooks/whatsapp",
            content=body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
        )
        assert resp.status_code == 200
        return resp.json()["replies"][0]

    # 1. Numéro client inconnu -> refusé sur /atelier
    unauth = send_from("22997999999", "/atelier alertes stock")
    assert unauth["intent"] == "staff_unauthorized"

    # 2. Livreur sans permission assistants_whatsapp:staff:use -> refusé
    livreur_denied = send_from("22997222222", "/staff alertes stock")
    assert livreur_denied["intent"] == "staff_unauthorized"

    # 3. Admin authentifié par téléphone : aide, requête stock, proposition et confirmation d'action
    help_reply = send_from("22997111111", "/atelier")
    assert help_reply["intent"] == "staff_help"

    stock_reply = send_from("22997111111", "/atelier alertes stock")
    assert stock_reply["intent"] == "stock_alerts"

    prop = send_from("22997111111", "/atelier Change le prix du Brownie à 6000")
    assert prop["intent"] == "action_proposed"
    action_id = prop["data"]["action_id"]
    assert f"/atelier confirmer {action_id}" in prop["answer"]

    confirmed = send_from("22997111111", f"/atelier confirmer {action_id}")
    assert confirmed["intent"] == "action_confirmed"
    assert client.get(f"/api/products/{prod_id}").json()["base_price"] == "6000.00"

