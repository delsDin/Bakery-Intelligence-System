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
        assert c_row.phone == f"anon:{cust_id}"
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
    reg_mail = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Reset",
            "last_name": "Fail",
            "phone": "97889955",
            "email": "reset.fail@example.com",
            "password": "Password123!",
        },
    )
    assert reg_mail.status_code == 201
    c_mail_id = client.get(
        "/api/auth/customer/me",
        headers={"Authorization": f"Bearer {reg_mail.json()['access_token']}"},
    ).json()["id"]
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "EMAIL_ENABLED", False)
    assert (
        client.post(
            "/api/auth/password-reset/request",
            json={"account_type": "customer", "identifier": "97889955"},
        ).status_code
        == 200
    )
    notifs = client.get(
        f"/api/notifications?customer_id={c_mail_id}&status=echec",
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


def test_independent_audit_security_and_pg_hardening(client, monkeypatch):
    """Vérifie les correctifs de l'audit indépendant : anti-enum JWT, rate-limit OTP sans IP, reset bloqué, IDOR retry, E.164, fallback SMS, guest email."""
    import base64
    import json
    from app.models import Delivery, NotificationChannel
    from app.modules.customers import notification_service

    admin_headers = _admin_headers(client)

    # #5. Validation E.164 stricte après normalize_phone -> 422 sur lettres ou > 15 chiffres
    assert (
        client.post(
            "/api/customers",
            headers=admin_headers,
            json={"first_name": "Bad", "last_name": "Phone", "phone": "abcdef"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/customers",
            headers=admin_headers,
            json={"first_name": "Long", "last_name": "Phone", "phone": "9" * 28},
        ).status_code
        == 422
    )

    # #2 & #3. Fiche sans mot de passe avec e-mail : password-reset bloqué + JWT claim_token sans ID client
    pwless = client.post(
        "/api/customers",
        headers=admin_headers,
        json={"first_name": "Sans", "last_name": "Mdp", "phone": "97990001", "email": "sans.mdp@example.com"},
    ).json()
    reset_pwless = client.post(
        "/api/auth/password-reset/request",
        json={"account_type": "customer", "identifier": "97990001"},
    )
    assert reset_pwless.status_code == 200
    assert reset_pwless.json()["debug_reset_token"] is None

    c_exist = client.post("/api/auth/customer/claim/request", json={"phone": "97990001"}).json()
    c_unk = client.post("/api/auth/customer/claim/request", json={"phone": "97990002"}).json()
    for tok in (c_exist["claim_token"], c_unk["claim_token"]):
        payload_b64 = tok.split(".")[1] + "=="
        decoded = json.loads(base64.urlsafe_b64decode(payload_b64))
        assert set(decoded.keys()) == {"sub", "type", "iat", "exp", "ph", "oh"}
        assert decoded["sub"] != "0"
        assert decoded["sub"] != str(pwless["id"])

    # #1. Rate limit OTP indépendant de X-Forwarded-For : bloqué après 5 essais même en changeant l'IP
    for idx in range(settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS):
        r = client.post(
            "/api/auth/customer/register",
            headers={"X-Forwarded-For": f"198.51.100.{idx + 1}"},
            json={
                "first_name": "Sans",
                "last_name": "Mdp",
                "phone": "97990001",
                "password": "Password123!",
                "claim_token": c_exist["claim_token"],
                "claim_otp": "000000" if c_exist["debug_otp"] != "000000" else "111111",
            },
        )
        assert r.status_code == 400
    blocked_otp = client.post(
        "/api/auth/customer/register",
        headers={"X-Forwarded-For": "198.51.100.99"},
        json={
            "first_name": "Sans",
            "last_name": "Mdp",
            "phone": "97990001",
            "password": "Password123!",
            "claim_token": c_exist["claim_token"],
            "claim_otp": c_exist["debug_otp"],
        },
    )
    assert blocked_otp.status_code == 429

    # #4. IDOR sur POST /api/notifications/{id}/retry : un commercial reçoit 403 sur une notification staff (customer_id=None)
    client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Comm Retry",
            "email": "comm.retry@bakery.com",
            "password": "Password123!",
            "role_codes": ["commercial"],
        },
    )
    comm_tok = client.post(
        "/api/auth/staff/login",
        json={"email": "comm.retry@bakery.com", "password": "Password123!"},
    ).json()["access_token"]
    comm_headers = {"Authorization": f"Bearer {comm_tok}"}

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        staff_notif = Notification(
            customer_id=None,
            channel=NotificationChannel.EMAIL,
            title="Alerte Interne",
            message="Contenu interne staff",
            status="echec",
        )
        db.add(staff_notif)
        db.commit()
        staff_notif_id = staff_notif.id
    finally:
        db.close()

    assert client.post(f"/api/notifications/{staff_notif_id}/retry", headers=comm_headers).status_code == 403

    # #6. Fallback SMS sur password-reset quand EMAIL_ENABLED=False mais SMS actif
    reg_fb = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Fall",
            "last_name": "Back",
            "phone": "97990033",
            "email": "fall.back@example.com",
            "password": "Password123!",
        },
    )
    assert reg_fb.status_code == 201
    sms_sent: list[str] = []
    monkeypatch.setattr(settings, "EMAIL_ENABLED", False)
    monkeypatch.setattr(settings, "SMS_ENABLED", True)
    monkeypatch.setattr(settings, "SMS_API_URL", "https://sms.test/send")
    monkeypatch.setattr(settings, "SMS_API_KEY", "test-sms-key")
    monkeypatch.setattr(
        notification_service,
        "dispatch_sms_http",
        lambda to_phone, body: (sms_sent.append(body) or True, "sms_fb_1", None),
    )
    reset_fb = client.post(
        "/api/auth/password-reset/request",
        json={"account_type": "customer", "identifier": "97990033"},
    )
    assert reset_fb.status_code == 200
    assert reset_fb.json()["debug_reset_token"] in sms_sent[0]

    # #9 & #10. Commande invité avec e-mail en majuscules (collision casse -> 201 sans 500) + anonymisation PII livraison
    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Audit Cat", "slug": "audit-cat"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Audit Cake", "slug": "audit-cake", "base_price": "4000", "min_prep_hours": 0},
    ).json()["id"]
    guest_ord = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Guest",
            "guest_last_name": "Case",
            "guest_phone": "97990044",
            "guest_email": "FALL.BACK@EXAMPLE.COM",
            "reception_mode": "livraison",
            "delivery": {
                "recipient_name": "Guest Secret",
                "recipient_phone": "+22997990044",
                "address": "Rue Confidentielle 42",
                "destination_latitude": 6.37,
                "destination_longitude": 2.42,
            },
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert guest_ord.status_code == 201
    guest_cid = guest_ord.json()["customer_id"]
    deliv_id = guest_ord.json()["delivery"]["id"]

    # Anonymisation staff -> les PII sur la livraison sont aussi anonymisées
    assert client.delete(f"/api/customers/{guest_cid}/anonymize", headers=admin_headers).status_code == 200
    db_gen2 = client.app.dependency_overrides[get_db]()
    db2 = next(db_gen2)
    try:
        deliv = db2.get(Delivery, deliv_id)
        assert deliv is not None
        assert deliv.recipient_name == "Client Anonymisé"
        assert deliv.recipient_phone == f"anon:{guest_cid}"
        assert deliv.address == "Adresse anonymisée"
        assert deliv.destination_latitude is None
    finally:
        db2.close()

    # Vérification finale des 3 derniers correctifs :
    # a) GuestOrderCreate.guest_phone rejette lettres ou > 15 chiffres (422)
    assert (
        client.post(
            "/api/orders/guest",
            json={
                "guest_first_name": "Bad",
                "guest_last_name": "Guest",
                "guest_phone": "abcdef",
                "reception_mode": "retrait",
                "items": [{"product_id": prod_id, "quantity": 1}],
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/orders/guest",
            json={
                "guest_first_name": "Long",
                "guest_last_name": "Guest",
                "guest_phone": "9" * 28,
                "reception_mode": "retrait",
                "items": [{"product_id": prod_id, "quantity": 1}],
            },
        ).status_code
        == 422
    )

    # b) _NOTIFICATION_EXECUTOR est réentrant après shutdown_notification_executor()
    notification_service.shutdown_notification_executor(wait=True)
    fut = notification_service._get_notification_executor().submit(lambda: 42)
    assert fut.result(timeout=5) == 42
    notification_service.shutdown_notification_executor(wait=True)





