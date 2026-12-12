"""Tests du dispatcher réel de notifications multi-canaux et des événements métier.

Couvre l'état opérationnel des canaux, le mode simulé, l'envoi réel Email SMTP
et API HTTP, l'envoi SMS, la mise à jour asynchrone via BackgroundTasks, la
reprise manuelle (retry) des échecs, l'isolation RBAC et le déclenchement
automatique sur les événements métier clés (commandes, livraisons, mot de passe).
"""

import smtplib

from app.core.config import settings
from app.modules.customers import notification_service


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


def test_notification_channels_status_and_simulated_mode(client):
    """Vérifie l'état des canaux, le mode simulé par défaut et le contrôle de permission."""
    headers = _admin_headers(client)

    status_resp = client.get("/api/notifications/channels-status", headers=headers)
    assert status_resp.status_code == 200
    body = status_resp.json()
    assert body["in_app"]["mode"] == "live"
    assert body["email"]["mode"] == "simule"
    assert body["sms"]["mode"] == "simule"
    assert body["whatsapp"]["mode"] == "simule"

    cust = client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Kofi", "last_name": "Sim", "phone": "+22997110022", "email": "kofi@example.com"},
    ).json()

    sim_email = client.post(
        "/api/notifications",
        headers=headers,
        json={"customer_id": cust["id"], "channel": "email", "title": "Test", "message": "Bonjour"},
    )
    assert sim_email.status_code == 201
    assert sim_email.json()["status"] == "simule"

    # Un livreur ne dispose pas de la permission customers:notifications:send
    client.post(
        "/api/users",
        headers=headers,
        json={
            "full_name": "Livreur Notif",
            "email": "livreur.notif@bakery.com",
            "password": "Password123!",
            "role_codes": ["livreur"],
        },
    )
    liv_tok = client.post(
        "/api/auth/staff/login",
        json={"email": "livreur.notif@bakery.com", "password": "Password123!"},
    ).json()["access_token"]
    assert client.get(
        "/api/notifications/channels-status",
        headers={"Authorization": f"Bearer {liv_tok}"},
    ).status_code == 403


def test_email_smtp_and_http_api_and_sms_dispatch_with_retry(client, monkeypatch):
    """Vérifie SMTP, API HTTP Email/SMS, gestion d'échec et reprise manuelle (retry)."""
    headers = _admin_headers(client)

    # 1. Test unitaire de l'adaptateur SMTP réel avec mock smtplib.SMTP
    sent_messages: list[str] = []

    class _FakeSMTP:
        def __init__(self, host: str, port: int, timeout: int = 10):
            self.host = host
            self.port = port
            self.tls_started = False
            self.logged_in = False

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def starttls(self):
            self.tls_started = True

        def login(self, user: str, pwd: str):
            self.logged_in = True

        def send_message(self, msg):
            sent_messages.append(f"{msg['To']}:{msg['Subject']}")

    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(settings, "SMTP_PORT", 587)
    monkeypatch.setattr(settings, "SMTP_USERNAME", "user")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "pass")
    ok_smtp, _, err_smtp = notification_service.dispatch_email_smtp("client@example.com", "Sujet", "Corps")
    assert ok_smtp is True and err_smtp is None
    assert sent_messages == ["client@example.com:Sujet"]

    # 2. Test API HTTP Email : échec initial -> filtrage back-office -> retry réussi
    monkeypatch.setattr(settings, "EMAIL_ENABLED", True)
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "http_api")
    monkeypatch.setattr(settings, "EMAIL_API_URL", "https://mail.test/send")
    monkeypatch.setattr(settings, "EMAIL_API_KEY", "test-mail-key")
    monkeypatch.setattr(
        notification_service,
        "dispatch_email_http",
        lambda to_email, subject, body: (False, None, "HTTPError 503"),
    )

    cust_email = client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Amina", "last_name": "Mail", "phone": "+22997220033", "email": "amina@example.com"},
    ).json()
    cust_no_email = client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Sans", "last_name": "Mail", "phone": "+22997220044"},
    ).json()

    # Client sans email -> échec propre immédiat
    missing_resp = client.post(
        "/api/notifications",
        headers=headers,
        json={"customer_id": cust_no_email["id"], "channel": "email", "title": "Info", "message": "Test"},
    )
    assert missing_resp.status_code == 201
    assert missing_resp.json()["status"] == "echec"
    assert missing_resp.json()["error_detail"] is not None

    # Client avec email -> BackgroundTasks exécute le mock en échec et met à jour le statut en base
    failed_create = client.post(
        "/api/notifications",
        headers=headers,
        json={"customer_id": cust_email["id"], "channel": "email", "title": "Facture", "message": "Merci"},
    )
    assert failed_create.status_code == 201
    notif_id = failed_create.json()["id"]

    failed_list = client.get(
        f"/api/notifications?status=echec&customer_id={cust_email['id']}",
        headers=headers,
    )
    assert failed_list.status_code == 200
    assert len(failed_list.json()) == 1
    assert failed_list.json()[0]["error_detail"] == "HTTPError 503"

    # Reprise après rétablissement du fournisseur
    monkeypatch.setattr(
        notification_service,
        "dispatch_email_http",
        lambda to_email, subject, body: (True, "mail_ext_123", None),
    )
    retry_resp = client.post(f"/api/notifications/{notif_id}/retry", headers=headers)
    assert retry_resp.status_code == 200

    sent_list = client.get(
        f"/api/notifications?status=envoye&customer_id={cust_email['id']}",
        headers=headers,
    )
    assert sent_list.status_code == 200
    assert sent_list.json()[0]["external_message_id"] == "mail_ext_123"

    # Relancer une notification déjà envoyée est refusé (400)
    assert client.post(f"/api/notifications/{notif_id}/retry", headers=headers).status_code == 400

    # 3. Test SMS HTTP API actif
    monkeypatch.setattr(settings, "SMS_ENABLED", True)
    monkeypatch.setattr(settings, "SMS_API_URL", "https://sms.test/send")
    monkeypatch.setattr(settings, "SMS_API_KEY", "test-sms-key")
    monkeypatch.setattr(
        notification_service,
        "dispatch_sms_http",
        lambda to_phone, message: (True, "sms_ext_456", None),
    )
    sms_resp = client.post(
        "/api/notifications",
        headers=headers,
        json={"customer_id": cust_email["id"], "channel": "sms", "title": "Alerte SMS", "message": "Prête"},
    )
    assert sms_resp.status_code == 201
    sms_list = client.get(
        f"/api/notifications?channel=sms&customer_id={cust_email['id']}",
        headers=headers,
    )
    assert sms_list.status_code == 200
    assert sms_list.json()[0]["status"] == "envoye"
    assert sms_list.json()[0]["external_message_id"] == "sms_ext_456"


def test_business_events_trigger_automatic_notifications(client):
    """Vérifie le déclenchement automatique sur commande (avec PIN), statuts, livraison et reset MDP."""
    headers = _admin_headers(client)

    cat_id = client.post("/api/categories", headers=headers, json={"name": "Events", "slug": "events-notif"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=headers,
        json={"category_id": cat_id, "name": "Bûche", "slug": "buche-notif", "base_price": "9000", "min_prep_hours": 0},
    ).json()["id"]

    reg = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Nadia",
            "last_name": "Events",
            "phone": "+22997334499",
            "email": "nadia.events@example.com",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    # 1. Création de commande en livraison -> notification automatique contenant référence + PIN
    order = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "livraison",
            "delivery": {
                "recipient_name": "Nadia Events",
                "recipient_phone": "+22997334499",
                "address": "Cotonou Akpakpa",
            },
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    ).json()
    pin = order["delivery"]["delivery_pin"]

    notifs_after_create = client.get("/api/notifications/customer/mine", headers=cust_headers).json()
    assert len(notifs_after_create) >= 1
    assert order["reference"] in notifs_after_create[0]["message"]
    assert "code PIN" in notifs_after_create[0]["message"]
    assert pin not in notifs_after_create[0]["message"]

    # 2. Transitions de statut et cycle livraison -> notifications automatiques de suivi
    for st in ("confirmee", "en_preparation", "prete"):
        assert client.patch(f"/api/orders/{order['id']}/status", headers=headers, json={"status": st}).status_code == 200
    assert client.post(f"/api/deliveries/{order['delivery']['id']}/start", headers=headers).status_code == 200
    assert client.post(
        f"/api/deliveries/{order['delivery']['id']}/confirm",
        headers=headers,
        json={"pin": pin},
    ).status_code == 200

    notifs_after_delivery = client.get("/api/notifications/customer/mine", headers=cust_headers).json()
    # Au moins : création + confirmée + prête + en livraison + livrée = 5 notifications
    assert len(notifs_after_delivery) >= 5

    # 3. Demande de réinitialisation de mot de passe -> notification email générée
    reset_resp = client.post(
        "/api/auth/password-reset/request",
        json={"account_type": "customer", "identifier": "+22997334499"},
    )
    assert reset_resp.status_code == 200
    email_notifs = client.get("/api/notifications?channel=email", headers=headers).json()
    assert any("réinitialisation de mot de passe" in n["message"] for n in email_notifs)
    debug_token = reset_resp.json()["debug_reset_token"]
    assert debug_token is not None
    assert all(debug_token not in n["message"] for n in email_notifs)

