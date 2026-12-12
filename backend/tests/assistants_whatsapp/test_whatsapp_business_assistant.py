"""Tests complets de l'assistant métier WhatsApp (client étendu et personnel par grade).

Couvre les opérations client (recherche par budget, panier multi-produits,
code promo, message sur gâteau, paiement Mobile Money, code PIN, parrainage,
avis produit, escalade humaine, annulation) ainsi que les commandes métier des
5 grades du personnel (livreur, production, commercial, stocks_finances, admin)
et leur isolation RBAC.
"""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import secrets

from app.core.config import settings


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _send_wa(client, phone: str, text: str, secret: str, name: str = "Client Test") -> dict:
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "123",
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
    raw = json.dumps(payload).encode("utf-8")
    sig = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    resp = client.post(
        "/api/webhooks/whatsapp",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["replies"][0]


def test_whatsapp_extended_customer_operations_cart_promo_payment_pin_review_and_cancel(client, monkeypatch):
    """Valide toutes les opérations client WhatsApp (panier multi-produits, promo, paiement, avis, annulation)."""
    secret = "wa-secret-customer-ext"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    from tests.assistants_whatsapp._llm_test_helpers import enable_mocked_llm_passthrough

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    enable_mocked_llm_passthrough(client, admin_headers, monkeypatch)

    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Patisseries Ext", "slug": "pat-ext"}
    ).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Brownie", "slug": "brownie-ext", "base_price": "4000.00"},
    )
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Cupcake", "slug": "cupcake-ext", "base_price": "2000.00"},
    )
    now = datetime.now(timezone.utc)
    client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Promo 10%",
            "code": "PROMO10",
            "discount_type": "percentage",
            "discount_value": "10.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    )

    phone = "22997001100"

    # 1. Recherche par budget
    budget = _send_wa(client, phone, "Quels produits à moins de 3000 ?", secret)
    assert budget["intent"] == "catalog_budget_search"
    assert len(budget["data"]["products"]) == 1
    assert budget["data"]["products"][0]["name"] == "Cupcake"

    # 2. Panier multi-produits + code promo + message personnalisé + confirmation
    assert _send_wa(client, phone, "Je veux commander deux Brownie", secret)["intent"] == "order_collecting_delivery"
    assert _send_wa(client, phone, "Retrait à l'atelier", secret)["intent"] == "order_collecting_date"
    assert _send_wa(client, phone, "Demain 14h", secret)["intent"] == "order_collecting_customer_name"
    assert _send_wa(client, phone, "Amina Diallo", secret)["intent"] == "order_collecting_phone"
    recap = _send_wa(client, phone, "même", secret)
    assert recap["intent"] == "order_awaiting_confirmation"

    added = _send_wa(client, phone, "Ajouter 1 Cupcake", secret)
    assert added["intent"] == "order_awaiting_confirmation"
    assert len(added["data"]["items"]) == 2
    assert added["data"]["total_amount"] == 10000.0

    with_promo = _send_wa(client, phone, "Code promo PROMO10", secret)
    assert with_promo["data"]["promotion_code"] == "PROMO10"

    with_msg = _send_wa(client, phone, "Message : Joyeux Anniversaire Amina", secret)
    assert with_msg["data"]["custom_message"] == "Joyeux Anniversaire Amina"

    created = _send_wa(client, phone, "Oui", secret)
    assert created["intent"] == "order_created"
    # 2*4000 + 1*2000 = 10000 - 10% = 9000
    assert created["data"]["total_amount"] == 9000.0
    order_ref = created["data"]["reference"]

    # 3. Initiation paiement Mobile Money depuis WhatsApp
    pay = _send_wa(client, phone, f"Payer {order_ref} par Mobile Money", secret)
    assert pay["intent"] == "payment_initiated"
    assert pay["data"]["amount"] == 9000.0
    assert pay["data"]["checkout_url"] is not None

    # 4. Parrainage et portefeuille
    ref_reply = _send_wa(client, phone, "Mon code parrainage", secret)
    assert ref_reply["intent"] == "customer_referral_wallet"
    assert ref_reply["data"]["referral_code"]

    # 5. Avis produit
    rev = _send_wa(client, phone, "Avis 5/5 sur Brownie : délicieux et fondant", secret)
    assert rev["intent"] == "review_submitted"
    assert rev["data"]["rating"] == 5

    # 6. Annulation commande par le client
    cancel = _send_wa(client, phone, f"Annuler ma commande {order_ref}", secret)
    assert cancel["intent"] == "order_cancelled_by_customer"
    assert cancel["data"]["status"] == "annulee"

    # 7. Escalade humaine (active ensuite le silence du bot)
    esc = _send_wa(client, phone, "Je veux parler à un conseiller humain", secret)
    assert esc["intent"] == "human_escalation"
    assert esc["data"]["escalated"] is True


def test_whatsapp_staff_commands_all_five_grades_and_rbac(client, monkeypatch):
    """Valide les commandes métier des 5 grades sur WhatsApp (livreur, production, commercial, finances, admin)."""
    secret = "wa-secret-staff-grades"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Création d'un compte par grade avec numéro WhatsApp distinct
    grades = [
        ("livreur", "Livreur Grade", "livreur.g@bakery-atelier.com", "+22997100001"),
        ("production", "Prod Grade", "prod.g@bakery-atelier.com", "+22997100002"),
        ("commercial", "Comm Grade", "comm.g@bakery-atelier.com", "+22997100003"),
        ("stocks_finances", "Fin Grade", "fin.g@bakery-atelier.com", "+22997100004"),
        ("admin", "Admin Grade", "admin.g@bakery-atelier.com", "+22997100005"),
    ]
    user_ids: dict[str, int] = {}
    for role, name, email, phone in grades:
        r = client.post(
            "/api/users",
            headers=admin_headers,
            json={"full_name": name, "email": email, "phone": phone, "password": "Password123!", "role_codes": [role]},
        )
        assert r.status_code == 201, r.text
        user_ids[role] = r.json()["id"]

    # Fiche livreur liée au compte livreur
    courier_id = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"full_name": "Livreur Grade", "phone": "+22997100001", "user_id": user_ids["livreur"]},
    ).json()["id"]

    # Produit, fournée atelier et commande en livraison
    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "G Grades", "slug": "g-grades"}
    ).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Citron", "slug": "tarte-grades", "base_price": "6000.00"},
    ).json()["id"]

    today_iso = datetime.now(timezone.utc).date().isoformat()
    batch_id = client.post(
        "/api/production/batches",
        headers=admin_headers,
        json={
            "production_date": today_iso,
            "slot": "matin",
            "product_id": prod_id,
            "assigned_user_id": user_ids["production"],
            "planned_quantity": 10,
        },
    ).json()["id"]

    order_resp = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Koffi",
            "guest_last_name": "Client",
            "guest_phone": "+22997888888",
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 2}],
            "delivery": {
                "recipient_name": "Koffi Client",
                "recipient_phone": "+22997888888",
                "address": "Cotonou Cadjehoun",
            },
        },
    )
    assert order_resp.status_code == 201
    order_data = order_resp.json()
    order_id = order_data["id"]
    order_ref = order_data["reference"]
    delivery_id = order_data["delivery"]["id"]
    delivery_pin = order_data["delivery"]["delivery_pin"]

    # Assignation au livreur
    assert (
        client.patch(
            f"/api/deliveries/{delivery_id}",
            headers=admin_headers,
            json={"courier_id": courier_id, "status": "assignee"},
        ).status_code
        == 200
    )

    # 1. GRADE LIVREUR : liste tournée (sans PIN), blocage si pas prête, démarrage puis confirmation PIN
    liv_list = _send_wa(client, "22997100001", "/atelier mes livraisons", secret)
    assert liv_list["intent"] == "courier_deliveries"
    assert len(liv_list["data"]["deliveries"]) == 1
    assert delivery_pin not in liv_list["answer"]

    not_ready = _send_wa(client, "22997100001", f"/atelier démarrer livraison #{delivery_id}", secret)
    assert not_ready["intent"] == "courier_delivery_not_ready"

    # Passage de la commande en prête
    for st in ("confirmee", "en_preparation", "prete"):
        client.patch(f"/api/orders/{order_id}/status", headers=admin_headers, json={"status": st})

    started = _send_wa(client, "22997100001", f"/atelier démarrer livraison #{delivery_id}", secret)
    assert started["intent"] == "courier_delivery_started"

    bad_pin = _send_wa(client, "22997100001", f"/atelier livrer #{delivery_id} pin 000000", secret)
    assert bad_pin["intent"] == "courier_pin_invalid"

    ok_pin = _send_wa(client, "22997100001", f"/atelier livrer #{delivery_id} pin {delivery_pin}", secret)
    assert ok_pin["intent"] == "courier_delivery_confirmed"

    # Livreur bloqué sur les commandes non livraison
    assert _send_wa(client, "22997100001", "/atelier alertes stock", secret)["intent"] == "staff_unauthorized"

    # 2. GRADE PRODUCTION : planning du jour, démarrage et clôture fournée, commandes à préparer, interdit santé système
    assert _send_wa(client, "22997100002", "/atelier planning du jour", secret)["intent"] == "production_daily_planning"
    assert _send_wa(client, "22997100002", f"/atelier démarrer fournée #{batch_id}", secret)["intent"] == "production_batch_started"
    done_b = _send_wa(client, "22997100002", f"/atelier terminer fournée #{batch_id} produit 9 perte 1", secret)
    assert done_b["intent"] == "production_batch_completed"
    assert done_b["data"]["produced_quantity"] == 9
    assert done_b["data"]["waste_quantity"] == 1
    assert _send_wa(client, "22997100002", "/atelier commandes à préparer", secret)["intent"] == "orders_to_prepare"
    assert _send_wa(client, "22997100002", "/atelier santé système", secret)["intent"] == "forbidden"

    # 3. GRADE COMMERCIAL : détail commande et fiche client
    det = _send_wa(client, "22997100003", f"/atelier détail {order_ref}", secret)
    assert det["intent"] == "order_detail"
    assert det["data"]["reference"] == order_ref
    prof = _send_wa(client, "22997100003", "/atelier client +22997888888", secret)
    assert prof["intent"] == "customer_profile"
    assert prof["data"]["orders_count"] == 1

    # 4. GRADE STOCKS_FINANCES : trésorerie et précision prévisions
    treas = _send_wa(client, "22997100004", "/atelier impayés clients", secret)
    assert treas["intent"] == "finance_treasury_summary"
    acc = _send_wa(client, "22997100004", "/atelier précision prévisions", secret)
    assert acc["intent"] == "forecast_accuracy_report"

    # 5. GRADE ADMIN : santé système, actions en attente, génération planning
    sys_h = _send_wa(client, "22997100005", "/atelier santé système", secret)
    assert sys_h["intent"] == "system_health_metrics"
    assert _send_wa(client, "22997100005", "/atelier actions en attente", secret)["intent"] == "pending_actions_list"
    gen_p = _send_wa(client, "22997100005", f"/atelier générer planning {today_iso}", secret)
    assert gen_p["intent"] == "production_planning_generated"

