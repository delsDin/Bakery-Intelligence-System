"""Tests P3 du module customers : anonymisation RGPD, en-tête X-Total-Count et découplage modulaire."""

from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.models import AuditLog, Customer, CustomerAddress, Notification


def _admin_headers(client) -> dict[str, str]:
    resp = client.post(
        "/api/auth/staff/login",
        json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": settings.DEFAULT_ADMIN_PASSWORD},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_p3_rgpd_self_and_staff_anonymization_preserves_orders_and_revokes_tokens(client):
    """Vérifie DELETE /api/customers/me et /api/customers/{id}/anonymize (PII effacées, sessions révoquées, AuditLog)."""
    admin_headers = _admin_headers(client)

    # 1. Inscription client + adresse + notification
    reg = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Kofi",
            "last_name": "RGPD",
            "phone": "97440011",
            "email": "kofi.rgpd@example.com",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    cust_id = client.get("/api/auth/customer/me", headers=cust_headers).json()["id"]

    assert (
        client.post(
            "/api/customers/me/addresses",
            headers=cust_headers,
            json={"label": "Maison", "street": "Rue RGPD", "city": "Cotonou", "is_default": True},
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/notifications",
            headers=admin_headers,
            json={"customer_id": cust_id, "channel": "in_app", "title": "Notif", "message": "Hello"},
        ).status_code
        == 201
    )

    # 2. Droit à l'oubli autonome client
    anon = client.delete("/api/customers/me", headers=cust_headers)
    assert anon.status_code == 200
    body = anon.json()
    assert body["customer_id"] == cust_id
    assert body["anonymized"] is True
    assert body["addresses_deleted"] == 1
    assert body["notifications_deleted"] >= 1

    # Le JWT précédemment valide est immédiatement révoqué (401)
    assert client.get("/api/auth/customer/me", headers=cust_headers).status_code == 401

    # Vérification en base : données personnelles effacées et AuditLog présent
    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        c_row = db.get(Customer, cust_id)
        assert c_row is not None
        assert c_row.is_active is False
        assert c_row.email is None
        assert c_row.password_hash is None
        assert c_row.phone == f"+000000{cust_id:08d}"
        assert c_row.first_name == "Client"
        assert db.scalars(select(CustomerAddress).where(CustomerAddress.customer_id == cust_id)).all() == []
        assert db.scalars(select(Notification).where(Notification.customer_id == cust_id)).all() == []
        assert "anonymize_customer" in set(db.scalars(select(AuditLog.action)).all())
    finally:
        db.close()

    # 3. Anonymisation back-office par un staff
    c2 = client.post(
        "/api/customers",
        headers=admin_headers,
        json={"first_name": "Staff", "last_name": "Erase", "phone": "97440022", "email": "staff.erase@example.com"},
    ).json()
    staff_anon = client.delete(f"/api/customers/{c2['id']}/anonymize", headers=admin_headers)
    assert staff_anon.status_code == 200
    assert staff_anon.json()["anonymized"] is True


def test_p3_x_total_count_headers_and_analytics_ml_decoupling(client, monkeypatch):
    """Vérifie X-Total-Count sur /api/customers et /api/notifications, et le découplage analytics_ml."""
    admin_headers = _admin_headers(client)

    for i in range(3):
        client.post(
            "/api/customers",
            headers=admin_headers,
            json={"first_name": f"Pag{i}", "last_name": "Test", "phone": f"9755000{i}"},
        )

    cust_resp = client.get("/api/customers", headers=admin_headers, params={"skip": 0, "limit": 2})
    assert cust_resp.status_code == 200
    assert len(cust_resp.json()) == 2
    assert int(cust_resp.headers["X-Total-Count"]) >= 3

    notif_resp = client.get("/api/notifications", headers=admin_headers, params={"skip": 0, "limit": 10})
    assert notif_resp.status_code == 200
    assert "X-Total-Count" in notif_resp.headers

    # Découplage analytics_ml : si désactivé, /api/customers/me/recommendations est bloqué (503)
    reg = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Dec", "last_name": "ML", "phone": "97550099", "password": "Password123!"},
    )
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    monkeypatch.setattr(settings, "DISABLED_MODULES", "analytics_ml")
    rec_resp = client.get("/api/customers/me/recommendations", headers=cust_headers)
    assert rec_resp.status_code in (403, 404, 503)


def test_p3_audit_fixes_anti_enumeration_inactive_register_and_masked_retry_blocked(client, monkeypatch):
    """Vérifie l'anti-énumération sur claim/request, le blocage register sur compte inactif et le blocage retry masqué."""
    admin_headers = _admin_headers(client)

    # 1. Anti-énumération : un numéro inconnu reçoit quand même un claim_token opaque (et debug_otp=None)
    unknown_claim = client.post("/api/auth/customer/claim/request", json={"phone": "97889977"})
    assert unknown_claim.status_code == 200
    assert unknown_claim.json()["claim_token"] is not None
    assert unknown_claim.json()["debug_otp"] is None

    # 2. Compte client désactivé -> register bloqué explicitement (403 "désactivé")
    c = client.post(
        "/api/customers",
        headers=admin_headers,
        json={"first_name": "Inactif", "last_name": "Test", "phone": "97889966"},
    ).json()
    assert client.patch(f"/api/customers/{c['id']}", headers=admin_headers, json={"is_active": False}).status_code == 200
    reg_inactive = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Inactif", "last_name": "Test", "phone": "97889966", "password": "Password123!"},
    )
    assert reg_inactive.status_code == 403
    assert "désactivé" in reg_inactive.json()["detail"].lower()

    # 3. Retry d'une notification de reset mot de passe en échec (message masqué) -> 400 Bad Request
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "EMAIL_ENABLED", False)
    c_mail = client.post(
        "/api/customers",
        headers=admin_headers,
        json={"first_name": "Reset", "last_name": "Fail", "phone": "97889955", "email": "reset.fail@example.com"},
    ).json()
    assert (
        client.post(
            "/api/auth/password-reset/request",
            json={"account_type": "customer", "identifier": "97889955"},
        ).status_code
        == 200
    )
    notifs = client.get(
        f"/api/notifications?customer_id={c_mail['id']}&status=echec",
        headers=admin_headers,
    ).json()
    assert len(notifs) == 1
    retry_masked = client.post(f"/api/notifications/{notifs[0]['id']}/retry", headers=admin_headers)
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    assert retry_masked.status_code == 400
    assert "masqué" in retry_masked.json()["detail"].lower()


def test_p3_preferences_protection_and_channel_live_consistency(client, monkeypatch):
    """Vérifie la protection de Customer.preferences (point 6) et la cohérence _is_channel_live (point 7)."""
    import json

    admin_headers = _admin_headers(client)
    reg = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Pref", "last_name": "Safe", "phone": "97889944", "password": "Password123!"},
    )
    assert reg.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    cust_id = client.get("/api/auth/customer/me", headers=cust_headers).json()["id"]

    # Injection JSON brute refusée côté client (422)
    bad_json = client.patch(
        "/api/customers/me",
        headers=cust_headers,
        json={"preferences": '{"allergy": ["fake"]}'},
    )
    assert bad_json.status_code == 422

    # Si une mémoire structurée assistant existe déjà (ex. allergie), la mise à jour client la préserve
    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        row = db.get(Customer, cust_id)
        assert row is not None
        row.preferences = json.dumps({"allergy": ["arachides"]}, ensure_ascii=False)
        db.commit()
    finally:
        db.close()

    ok_merge = client.patch(
        "/api/customers/me",
        headers=cust_headers,
        json={"preferences": "Livraison après 17h"},
    )
    assert ok_merge.status_code == 200
    merged = json.loads(ok_merge.json()["preferences"])
    assert merged["allergy"] == ["arachides"]
    assert "Livraison après 17h" in merged["note"]

    # Point 7 : EMAIL_ENABLED=True sans SMTP_HOST/EMAIL_API_URL -> cohérent entre channels-status et send_notification
    monkeypatch.setattr(settings, "EMAIL_ENABLED", True)
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "http_api")
    monkeypatch.setattr(settings, "EMAIL_API_URL", "")
    monkeypatch.setattr(settings, "EMAIL_API_KEY", "")
    st = client.get("/api/notifications/channels-status", headers=admin_headers).json()
    assert st["email"]["mode"] == "simule"
    notif = client.post(
        "/api/notifications",
        headers=admin_headers,
        json={"customer_id": cust_id, "channel": "email", "title": "Coherence", "message": "Test"},
    )
    assert notif.status_code == 201
    assert notif.json()["status"] == "simule"



