"""Tests P2 du module customers : bornes, LIKE, adresses défaut unique/PATCH/staff, canal préféré et rate limit."""

from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import notification_send_rate_limiter
from app.models import Customer
from app.modules.customers import notification_service


def _admin_headers(client) -> dict[str, str]:
    resp = client.post(
        "/api/auth/staff/login",
        json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": settings.DEFAULT_ADMIN_PASSWORD},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_p2_validation_bounds_like_escaping_and_fk_checks(client):
    """Vérifie skip>=0, limit>=1, échappement LIKE, bornes schémas, Enum status et FK notifications."""
    headers = _admin_headers(client)

    client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Promo%Client", "last_name": "Alpha", "phone": "97110001"},
    )
    client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Normal", "last_name": "Beta", "phone": "97110002"},
    )

    # Échappement LIKE sur q=% (ne doit renvoyer que Promo%Client, pas toute la base)
    res_pct = client.get("/api/customers", headers=headers, params={"q": "%"})
    assert res_pct.status_code == 200
    assert [c["first_name"] for c in res_pct.json()] == ["Promo%Client"]

    # Bornes pagination
    assert client.get("/api/customers", headers=headers, params={"skip": -1}).status_code == 422
    assert client.get("/api/customers", headers=headers, params={"limit": 0}).status_code == 422
    assert client.get("/api/notifications", headers=headers, params={"skip": -5}).status_code == 422
    assert client.get("/api/notifications", headers=headers, params={"status": "statut_invalide"}).status_code == 422

    # Contrôle FK sur POST /api/notifications -> 404 (et non violation FK 500 sous PostgreSQL)
    assert (
        client.post(
            "/api/notifications",
            headers=headers,
            json={"customer_id": 999999, "channel": "in_app", "title": "Test", "message": "Hello"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/notifications",
            headers=headers,
            json={"order_id": 999999, "channel": "in_app", "title": "Test", "message": "Hello"},
        ).status_code
        == 404
    )


def test_p2_addresses_unique_default_patch_gps_and_staff_crud(client):
    """Vérifie l'unicité de l'adresse par défaut, le PATCH client, les bornes GPS et le CRUD staff."""
    headers = _admin_headers(client)
    reg = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Adr", "last_name": "Client", "phone": "97220011", "password": "Password123!"},
    )
    assert reg.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    cust_id = client.get("/api/auth/customer/me", headers=cust_headers).json()["id"]

    # Bornes street > 255 et latitude invalide -> 422
    assert (
        client.post(
            "/api/customers/me/addresses",
            headers=cust_headers,
            json={"street": "x" * 300, "city": "Cotonou"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/customers/me/addresses",
            headers=cust_headers,
            json={"street": "Rue 1", "city": "Cotonou", "latitude": 120.0},
        ).status_code
        == 422
    )

    # 2 adresses avec is_default=True -> la 2e bascule automatiquement la 1re à False
    a1 = client.post(
        "/api/customers/me/addresses",
        headers=cust_headers,
        json={"label": "Maison", "street": "Rue A", "city": "Cotonou", "latitude": 6.37, "longitude": 2.42, "is_default": True},
    )
    assert a1.status_code == 201
    a2 = client.post(
        "/api/customers/me/addresses",
        headers=cust_headers,
        json={"label": "Bureau", "street": "Rue B", "city": "Calavi", "is_default": True},
    )
    assert a2.status_code == 201

    addrs = client.get("/api/customers/me/addresses", headers=cust_headers).json()
    defaults = [a for a in addrs if a["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["id"] == a2.json()["id"]

    # PATCH client : rebasculer a1 en défaut + rejet is_default=null (422)
    assert (
        client.patch(
            f"/api/customers/me/addresses/{a1.json()['id']}",
            headers=cust_headers,
            json={"is_default": None},
        ).status_code
        == 422
    )
    upd = client.patch(
        f"/api/customers/me/addresses/{a1.json()['id']}",
        headers=cust_headers,
        json={"street": "Rue A Modifiée", "is_default": True},
    )
    assert upd.status_code == 200
    assert upd.json()["street"] == "Rue A Modifiée"
    addrs_after = client.get("/api/customers/me/addresses", headers=cust_headers).json()
    assert [a["id"] for a in addrs_after if a["is_default"]] == [a1.json()["id"]]

    # CRUD staff des adresses client
    staff_list = client.get(f"/api/customers/{cust_id}/addresses", headers=headers)
    assert staff_list.status_code == 200 and len(staff_list.json()) == 2
    staff_add = client.post(
        f"/api/customers/{cust_id}/addresses",
        headers=headers,
        json={"label": "Atelier", "street": "Rue C", "city": "Cotonou"},
    )
    assert staff_add.status_code == 201
    aid3 = staff_add.json()["id"]
    assert client.patch(f"/api/customers/{cust_id}/addresses/{aid3}", headers=headers, json={"city": "Porto-Novo"}).status_code == 200
    assert client.delete(f"/api/customers/{cust_id}/addresses/{aid3}", headers=headers).status_code == 204


def test_p2_preferred_channel_single_external_retry_prod_and_rate_limit(client, monkeypatch):
    """Vérifie le routage canal préféré unique, la cohérence retry prod + retry_count et le rate limit."""
    headers = _admin_headers(client)
    notification_send_rate_limiter.reset()

    reg = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Pref",
            "last_name": "Canal",
            "phone": "97330022",
            "email": "pref.canal@example.com",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    # Le client choisit EMAIL comme canal préféré
    patch_pref = client.patch(
        "/api/customers/me",
        headers=cust_headers,
        json={"preferred_channel": "email", "marketing_opt_in": True, "whatsapp_opt_in": False},
    )
    assert patch_pref.status_code == 200
    assert patch_pref.json()["preferred_channel"] == "email"
    assert patch_pref.json()["marketing_opt_in"] is True
    assert patch_pref.json()["whatsapp_opt_in"] is False
    cust_id = patch_pref.json()["id"]

    # Email ET SMS actifs -> seul Email doit être envoyé (en plus de IN_APP), pas SMS
    emails_sent: list[str] = []
    sms_sent: list[str] = []
    monkeypatch.setattr(settings, "EMAIL_ENABLED", True)
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "http_api")
    monkeypatch.setattr(settings, "EMAIL_API_URL", "https://mail.test/send")
    monkeypatch.setattr(settings, "EMAIL_API_KEY", "test-mail-key")
    monkeypatch.setattr(settings, "SMS_ENABLED", True)
    monkeypatch.setattr(settings, "SMS_API_URL", "https://sms.test/send")
    monkeypatch.setattr(settings, "SMS_API_KEY", "test-sms-key")
    monkeypatch.setattr(
        notification_service,
        "dispatch_email_http",
        lambda to_email, subject, body: (emails_sent.append(body) or True, "em_pref_1", None),
    )
    monkeypatch.setattr(
        notification_service,
        "dispatch_sms_http",
        lambda to_phone, body: (sms_sent.append(body) or True, "sms_pref_1", None),
    )

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        cust = db.get(Customer, cust_id)
        notification_service._notify_customer_multichannel(
            db,
            customer=cust,
            order_id=None,
            title="Test Préférence",
            message="Un seul canal externe",
            commit=False,
        )
        db.commit()
    finally:
        db.close()

    assert emails_sent == ["Un seul canal externe"]
    assert sms_sent == []

    # Retry en production avec canal désactivé -> reste 'echec' et incrémente retry_count
    monkeypatch.setattr(settings, "SMS_ENABLED", False)
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    failed = client.post(
        "/api/notifications",
        headers=headers,
        json={"customer_id": cust_id, "channel": "sms", "title": "Prod", "message": "Test prod"},
    )
    assert failed.status_code == 201
    assert failed.json()["status"] == "echec"
    nid = failed.json()["id"]

    retried = client.post(f"/api/notifications/{nid}/retry", headers=headers)
    assert retried.status_code == 200
    assert retried.json()["status"] == "echec"
    assert retried.json()["retry_count"] == 1
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")

    # Rate limit sur POST /api/notifications -> 429
    monkeypatch.setattr(notification_send_rate_limiter, "_max_requests", 2)
    notification_send_rate_limiter.reset()
    assert (
        client.post(
            "/api/notifications",
            headers=headers,
            json={"customer_id": cust_id, "channel": "in_app", "title": "RL1", "message": "1"},
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/notifications",
            headers=headers,
            json={"customer_id": cust_id, "channel": "in_app", "title": "RL2", "message": "2"},
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/notifications",
            headers=headers,
            json={"customer_id": cust_id, "channel": "in_app", "title": "RL3", "message": "3"},
        ).status_code
        == 429
    )
    notification_send_rate_limiter.reset()

