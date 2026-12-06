"""Tests de l'adaptateur Mobile Money (initiation, webhook HMAC et idempotence).

Couvre l'état opérationnel de l'adaptateur, l'initiation par client connecté,
invité (guest_token) et personnel, l'isolation anti accès croisé, la signature
HMAC fail closed, la réconciliation atomique/idempotente des callbacks et les
garde-fous métier (surpaiement, commande annulée).
"""

from decimal import Decimal
import hashlib
import hmac
import json

from app.core.config import settings
from app.modules.payments import provider_service


def _admin_headers(client) -> dict[str, str]:
    resp = client.post(
        "/api/auth/staff/login",
        json={
            "email": settings.DEFAULT_ADMIN_EMAIL,
            "password": settings.DEFAULT_ADMIN_PASSWORD,
        },
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _sign_mm(raw_body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def _seed_product(client, admin_headers: dict[str, str], slug_suffix: str) -> int:
    cat_id = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": f"Cat MM {slug_suffix}", "slug": f"cat-mm-{slug_suffix}"},
    ).json()["id"]
    return client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat_id,
            "name": f"Gâteau MM {slug_suffix}",
            "slug": f"gateau-mm-{slug_suffix}",
            "base_price": "10000",
            "min_prep_hours": 0,
        },
    ).json()["id"]


def test_mobile_money_status_initiate_idempotence_and_access_control(client):
    """Vérifie le statut adaptateur, l'initiation client/invité, l'idempotence et le cloisonnement."""
    admin_headers = _admin_headers(client)
    prod_id = _seed_product(client, admin_headers, "init")

    st = client.get("/api/payments/mobile-money/status", headers=admin_headers)
    assert st.status_code == 200
    assert st.json()["mode"] == "simule"

    # Deux clients distincts
    c1_tok = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Ali", "last_name": "One", "phone": "+22997101010", "password": "Password123!"},
    ).json()["access_token"]
    c2_tok = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Bea", "last_name": "Two", "phone": "+22997202020", "password": "Password123!"},
    ).json()["access_token"]
    c1_headers = {"Authorization": f"Bearer {c1_tok}"}
    c2_headers = {"Authorization": f"Bearer {c2_tok}"}

    order = client.post(
        "/api/orders/customer",
        headers=c1_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()

    # Client 2 interdit d'initier le paiement de la commande du client 1
    assert client.post(
        "/api/payments/mobile-money/initiate",
        headers=c2_headers,
        json={"order_id": order["id"], "phone_number": "+22997202020"},
    ).status_code == 403

    # Client 1 initie avec clé d'idempotence : deux appels renvoient le même paiement
    init1 = client.post(
        "/api/payments/mobile-money/initiate",
        headers=c1_headers,
        json={"order_id": order["id"], "phone_number": "+229 97 10 10 10", "idempotency_key": "idem-order-1"},
    )
    assert init1.status_code == 201
    p1 = init1.json()
    assert p1["status"] == "en_attente"
    assert p1["provider_transaction_id"] is not None
    assert p1["checkout_url"] is not None

    init2 = client.post(
        "/api/payments/mobile-money/initiate",
        headers=c1_headers,
        json={"order_id": order["id"], "phone_number": "+22997101010", "idempotency_key": "idem-order-1"},
    )
    assert init2.status_code == 201
    assert init2.json()["id"] == p1["id"]

    # Initiation par un client invité avec guest_token valide vs invalide
    guest_order = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Invite",
            "guest_last_name": "Pay",
            "guest_phone": "+22997303030",
            "reception_mode": "retrait",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    ).json()
    assert client.post(
        "/api/payments/mobile-money/initiate",
        json={"order_id": guest_order["id"], "phone_number": "+22997303030", "guest_token": "faux_token"},
    ).status_code == 403
    guest_init = client.post(
        "/api/payments/mobile-money/initiate",
        json={
            "order_id": guest_order["id"],
            "phone_number": "+22997303030",
            "guest_token": guest_order["guest_access_token"],
        },
    )
    assert guest_init.status_code == 201
    assert guest_init.json()["status"] == "en_attente"


def test_mobile_money_webhook_hmac_reconciliation_and_idempotence(client, monkeypatch):
    """Vérifie HMAC fail closed, confirmation webhook, rejeu idempotent, échec et remboursement."""
    admin_headers = _admin_headers(client)
    prod_id = _seed_product(client, admin_headers, "wh")

    # Politique fail closed en production sans secret
    monkeypatch.setattr(settings, "MOBILE_MONEY_WEBHOOK_SECRET", "")
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert provider_service.verify_webhook_signature(b"{}", None) is False

    secret = "mm-webhook-secret-key"
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "MOBILE_MONEY_WEBHOOK_SECRET", secret)

    c_tok = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Saliou", "last_name": "Wh", "phone": "+22997404040", "password": "Password123!"},
    ).json()["access_token"]
    c_headers = {"Authorization": f"Bearer {c_tok}"}

    order = client.post(
        "/api/orders/customer",
        headers=c_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()
    pay = client.post(
        "/api/payments/mobile-money/initiate",
        headers=c_headers,
        json={"order_id": order["id"], "phone_number": "+22997404040"},
    ).json()
    tx_id = pay["provider_transaction_id"]

    wh_body = json.dumps({"provider_transaction_id": tx_id, "status": "succeeded"}).encode("utf-8")

    # Signature absente ou invalide -> 403
    assert client.post("/api/payments/mobile-money/webhook", content=wh_body).status_code == 403
    assert client.post(
        "/api/payments/mobile-money/webhook",
        content=wh_body,
        headers={"X-MobileMoney-Signature": "sha256=invalide"},
    ).status_code == 403

    # Signature valide -> confirmation et solde à 0
    ok_sig = _sign_mm(wh_body, secret)
    wh1 = client.post(
        "/api/payments/mobile-money/webhook",
        content=wh_body,
        headers={"X-MobileMoney-Signature": ok_sig},
    )
    assert wh1.status_code == 200
    assert wh1.json()["processed"] is True
    assert wh1.json()["idempotent_replay"] is False
    assert wh1.json()["payment_status"] == "confirme"
    assert Decimal(wh1.json()["order_balance_due"]) == Decimal("0.00")

    # Rejeu du même webhook -> idempotent
    wh2 = client.post(
        "/api/payments/mobile-money/webhook",
        content=wh_body,
        headers={"X-MobileMoney-Signature": ok_sig},
    )
    assert wh2.status_code == 200
    assert wh2.json()["processed"] is False
    assert wh2.json()["idempotent_replay"] is True

    # Notification client générée pour le paiement confirmé
    notifs = client.get("/api/notifications/customer/mine", headers=c_headers).json()
    assert any("Paiement confirmé" in n["title"] for n in notifs)

    # Remboursement via webhook -> solde recalculé
    ref_body = json.dumps({"provider_transaction_id": tx_id, "status": "refunded", "reason": "Remboursement client"}).encode("utf-8")
    wh_ref = client.post(
        "/api/payments/mobile-money/webhook",
        content=ref_body,
        headers={"X-MobileMoney-Signature": _sign_mm(ref_body, secret)},
    )
    assert wh_ref.status_code == 200
    assert wh_ref.json()["payment_status"] == "rembourse"
    assert Decimal(wh_ref.json()["order_balance_due"]) == Decimal("10000.00")

    # Échec sur une nouvelle tentative
    pay2 = client.post(
        "/api/payments/mobile-money/initiate",
        headers=c_headers,
        json={"order_id": order["id"], "phone_number": "+22997404040"},
    ).json()
    fail_body = json.dumps(
        {"provider_transaction_id": pay2["provider_transaction_id"], "status": "failed", "error_message": "Solde insuffisant"}
    ).encode("utf-8")
    wh_fail = client.post(
        "/api/payments/mobile-money/webhook",
        content=fail_body,
        headers={"X-MobileMoney-Signature": _sign_mm(fail_body, secret)},
    )
    assert wh_fail.status_code == 200
    assert wh_fail.json()["payment_status"] == "rejete"


def test_mobile_money_guards_cancelled_order_overpayment_and_live_mock(client, monkeypatch):
    """Vérifie les garde-fous surpaiement/annulation et le mode fournisseur live mocké."""
    admin_headers = _admin_headers(client)
    prod_id = _seed_product(client, admin_headers, "guard")
    cust_id = client.post(
        "/api/customers",
        headers=admin_headers,
        json={"first_name": "Paul", "last_name": "Guard", "phone": "+22997505050"},
    ).json()["id"]

    order = client.post(
        "/api/orders",
        headers=admin_headers,
        json={
            "customer_id": cust_id,
            "channel": "web",
            "reception_mode": "retrait",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    ).json()

    # Surpaiement refusé (400)
    assert client.post(
        "/api/payments/mobile-money/initiate",
        headers=admin_headers,
        json={"order_id": order["id"], "amount": "50000", "phone_number": "+22997505050"},
    ).status_code == 400

    # Mode live mocké
    monkeypatch.setattr(settings, "MOBILE_MONEY_ENABLED", True)
    monkeypatch.setattr(settings, "MOBILE_MONEY_PROVIDER", "fedapay")
    monkeypatch.setattr(settings, "MOBILE_MONEY_API_URL", "https://api.fedapay.test/v1/transactions")
    monkeypatch.setattr(settings, "MOBILE_MONEY_API_KEY", "sk_test_123")
    monkeypatch.setattr(
        provider_service,
        "call_provider_initiate",
        lambda **kwargs: (True, "FEDA-TX-001", "https://checkout.fedapay.test/FEDA-TX-001", None),
    )
    live_pay = client.post(
        "/api/payments/mobile-money/initiate",
        headers=admin_headers,
        json={"order_id": order["id"], "amount": "5000", "phone_number": "+22997505050"},
    )
    assert live_pay.status_code == 201
    assert live_pay.json()["provider_name"] == "fedapay"
    assert live_pay.json()["provider_transaction_id"] == "FEDA-TX-001"
    assert live_pay.json()["checkout_url"] == "https://checkout.fedapay.test/FEDA-TX-001"

    # Commande annulée -> initiation refusée (400)
    assert client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": "annulee"}).status_code == 200
    assert client.post(
        "/api/payments/mobile-money/initiate",
        headers=admin_headers,
        json={"order_id": order["id"], "phone_number": "+22997505050"},
    ).status_code == 400

