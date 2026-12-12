"""Tests unitaires et d'intégration ciblés pour couvrir >95 % du module customers."""

import smtplib
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models import Customer, Notification, NotificationChannel
from app.modules.assistants_whatsapp import whatsapp_service
from app.modules.customers import notification_service


def _admin_headers(client) -> dict[str, str]:
    resp = client.post(
        "/api/auth/staff/login",
        json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": settings.DEFAULT_ADMIN_PASSWORD},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_notification_service_adapters_and_retry_branches(client, monkeypatch):
    """Couvre SMTP SSL/erreur, Email/SMS HTTP API, WhatsApp template/désactivé, retry IN_APP/plafond/sync."""
    headers = _admin_headers(client)

    # 1. SMTP : hôte manquant, SSL port 465, exception SMTP
    monkeypatch.setattr(settings, "SMTP_HOST", "")
    assert notification_service.dispatch_email_smtp("a@b.com", "S", "B")[0] is False

    class _FakeSMTPSSL:
        def __init__(self, host, port, timeout=10):
            self.logged = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, u, p):
            self.logged = True

        def send_message(self, msg):
            pass

    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSMTPSSL)
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.ssl.test")
    monkeypatch.setattr(settings, "SMTP_PORT", 465)
    monkeypatch.setattr(settings, "SMTP_USERNAME", "u")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "p")
    ok_ssl, _, err_ssl = notification_service.dispatch_email_smtp("a@b.com", "S", "B")
    assert ok_ssl is True and err_ssl is None

    def _boom_ssl(*args, **kwargs):
        raise OSError("conn refused")

    monkeypatch.setattr(smtplib, "SMTP_SSL", _boom_ssl)
    ok_err, _, err_msg = notification_service.dispatch_email_smtp("a@b.com", "S", "B")
    assert ok_err is False and err_msg is not None and "Erreur SMTP" in err_msg

    # 2. Email HTTP API : non configuré, succès avec messageId, échec
    monkeypatch.setattr(settings, "EMAIL_API_URL", "")
    monkeypatch.setattr(settings, "EMAIL_API_KEY", "")
    assert notification_service.dispatch_email_http("a@b.com", "S", "B")[0] is False

    monkeypatch.setattr(settings, "EMAIL_API_URL", "https://mail.test/v1")
    monkeypatch.setattr(settings, "EMAIL_API_KEY", "k")
    monkeypatch.setattr(
        notification_service,
        "post_json",
        lambda *a, **kw: (True, 200, {"messageId": "m-123"}, None),
    )
    assert notification_service.dispatch_email_http("a@b.com", "S", "B") == (True, "m-123", None)
    monkeypatch.setattr(notification_service, "post_json", lambda *a, **kw: (False, 502, None, "Bad Gateway"))
    assert notification_service.dispatch_email_http("a@b.com", "S", "B") == (False, None, "Bad Gateway")

    # 3. SMS HTTP API : non configuré, succès avec sid, échec
    monkeypatch.setattr(settings, "SMS_API_URL", "")
    monkeypatch.setattr(settings, "SMS_API_KEY", "")
    assert notification_service.dispatch_sms_http("+22997000001", "Hi")[0] is False

    monkeypatch.setattr(settings, "SMS_API_URL", "https://sms.test/v1")
    monkeypatch.setattr(settings, "SMS_API_KEY", "k")
    monkeypatch.setattr(
        notification_service,
        "post_json",
        lambda *a, **kw: (True, 200, {"sid": "s-456"}, None),
    )
    assert notification_service.dispatch_sms_http("+22997000001", "Hi") == (True, "s-456", None)
    monkeypatch.setattr(notification_service, "post_json", lambda *a, **kw: (False, 500, None, None))
    assert notification_service.dispatch_sms_http("+22997000001", "Hi") == (False, None, "Erreur HTTP SMS")

    # 4. _dispatch_to_provider : EMAIL SMTP, WHATSAPP désactivé, WHATSAPP template, WHATSAPP standard, IN_APP
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "smtp")
    monkeypatch.setattr(notification_service, "dispatch_email_smtp", lambda *a: (True, None, None))
    assert notification_service._dispatch_to_provider(NotificationChannel.EMAIL, "a@b.com", "T", "M")[0] is True

    monkeypatch.setattr(settings, "DISABLED_MODULES", "assistants_whatsapp")
    ok_dis, _, err_dis = notification_service._dispatch_to_provider(NotificationChannel.WHATSAPP, "+22997000001", "T", "M")
    assert ok_dis is False and err_dis == "Module assistants_whatsapp désactivé"
    monkeypatch.setattr(settings, "DISABLED_MODULES", "")

    monkeypatch.setattr(settings, "WHATSAPP_TEMPLATE_ORDER_UPDATE", "order_tpl")
    monkeypatch.setattr(
        whatsapp_service,
        "dispatch_whatsapp_template_http",
        lambda **kw: (True, "wamid.tpl1", None),
    )
    monkeypatch.setattr(
        whatsapp_service,
        "dispatch_whatsapp_http",
        lambda *a, **kw: (True, "wamid.txt1", None),
    )
    assert notification_service._dispatch_to_provider(
        NotificationChannel.WHATSAPP, "+22997000001", "T", "M", prefer_whatsapp_template=True
    ) == (True, "wamid.tpl1", None)
    assert notification_service._dispatch_to_provider(
        NotificationChannel.WHATSAPP, "+22997000001", "T", "M", prefer_whatsapp_template=False
    ) == (True, "wamid.txt1", None)
    assert notification_service._dispatch_to_provider(NotificationChannel.IN_APP, "", "T", "M") == (True, None, None)

    # 5. _is_channel_live(IN_APP), _resolve_recipient(IN_APP), _select_best_external_channel (in_app / whatsapp)
    assert notification_service._is_channel_live(NotificationChannel.IN_APP) is True
    assert notification_service._resolve_recipient(NotificationChannel.IN_APP, None, None, None) is None

    # 6. Retry branches : 404, plafond MAX_NOTIFICATION_RETRIES, IN_APP, destinataire manquant, simulé, synchrone + exception
    assert client.post("/api/notifications/999999/retry", headers=headers).status_code == 404
    assert client.get("/api/notifications", headers=headers, params={"order_id": 1}).status_code == 200

    cust = client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Retry", "last_name": "Cov", "phone": "97660011", "preferred_channel": "in_app"},
    ).json()
    cid = cust["id"]

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        cust_row = db.get(Customer, cid)
        assert cust_row is not None
        assert notification_service._select_best_external_channel(cust_row) is None

        # Canal WhatsApp actif et préféré
        cust_row.preferred_channel = "whatsapp"
        monkeypatch.setattr(settings, "WHATSAPP_ENABLED", True)
        monkeypatch.setattr(settings, "WHATSAPP_ACCESS_TOKEN", "tok")
        monkeypatch.setattr(settings, "WHATSAPP_PHONE_NUMBER_ID", "pid")
        assert notification_service._select_best_external_channel(cust_row) == NotificationChannel.WHATSAPP

        # notify_password_reset fallback WhatsApp lorsque seul WhatsApp est live
        monkeypatch.setattr(settings, "EMAIL_ENABLED", False)
        monkeypatch.setattr(settings, "SMS_ENABLED", False)
        notification_service.notify_password_reset(db, reset_token="tok_wa_123", customer=cust_row)

        # Retry IN_APP
        n_inapp = Notification(customer_id=cid, channel=NotificationChannel.IN_APP, title="InApp", message="Msg", status="echec")
        db.add(n_inapp)
        # Retry destinataire manquant (email sur client sans email)
        n_no_email = Notification(customer_id=cid, channel=NotificationChannel.EMAIL, title="NoMail", message="Msg", status="echec")
        db.add(n_no_email)
        # Retry simulé (canal désactivé hors prod)
        n_sim = Notification(customer_id=cid, channel=NotificationChannel.SMS, title="Sim", message="Msg", status="echec")
        db.add(n_sim)
        # Retry plafond atteint
        n_max = Notification(
            customer_id=cid,
            channel=NotificationChannel.SMS,
            title="Max",
            message="Msg",
            status="echec",
            retry_count=notification_service.MAX_NOTIFICATION_RETRIES,
        )
        db.add(n_max)
        # Retry synchrone WhatsApp (succès + exception)
        n_sync_ok = Notification(customer_id=cid, channel=NotificationChannel.WHATSAPP, title="SyncOK", message="Msg", status="echec")
        n_sync_err = Notification(customer_id=cid, channel=NotificationChannel.WHATSAPP, title="SyncErr", message="Msg", status="echec")
        db.add_all([n_sync_ok, n_sync_err])
        db.commit()

        r_inapp = notification_service.retry_failed_notification(db, n_inapp.id)
        assert r_inapp.status == "envoye" and r_inapp.retry_count == 1

        r_no_email = notification_service.retry_failed_notification(db, n_no_email.id)
        assert r_no_email.status == "echec" and r_no_email.retry_count == 1

        r_sim = notification_service.retry_failed_notification(db, n_sim.id)
        assert r_sim.status == "simule" and r_sim.retry_count == 1

        assert client.post(f"/api/notifications/{n_max.id}/retry", headers=headers).status_code == 400

        monkeypatch.setattr(
            whatsapp_service,
            "dispatch_whatsapp_template_http",
            lambda **kw: (True, "wamid.tpl_sync_2", None),
        )
        r_sync_ok = notification_service.retry_failed_notification(db, n_sync_ok.id, background_tasks=None)
        assert r_sync_ok.status == "envoye" and r_sync_ok.external_message_id == "wamid.tpl_sync_2"

        def _crash_wa(*a, **kw):
            raise RuntimeError("wa crashed")

        monkeypatch.setattr(whatsapp_service, "dispatch_whatsapp_template_http", _crash_wa)
        monkeypatch.setattr(whatsapp_service, "dispatch_whatsapp_http", _crash_wa)
        r_sync_err = notification_service.retry_failed_notification(db, n_sync_err.id, background_tasks=None)
        assert r_sync_err.status == "echec" and "RuntimeError" in (r_sync_err.error_detail or "")
    finally:
        db.close()


def test_customers_router_error_paths_limits_and_schemas_branches(client, monkeypatch):
    """Couvre les 404, 409 e-mail, plafond 20 adresses, IntegrityError, recommandations et champs optionnels."""
    headers = _admin_headers(client)

    # 404 clients inexistants sur toutes les routes staff
    assert client.get("/api/customers/999999", headers=headers).status_code == 404
    assert client.patch("/api/customers/999999", headers=headers, json={"first_name": "X"}).status_code == 404
    assert client.delete("/api/customers/999999/anonymize", headers=headers).status_code == 404
    assert client.get("/api/customers/999999/addresses", headers=headers).status_code == 404
    assert (
        client.post("/api/customers/999999/addresses", headers=headers, json={"street": "R", "city": "C"}).status_code
        == 404
    )
    assert client.patch("/api/customers/999999/addresses/1", headers=headers, json={"city": "C"}).status_code == 404
    assert client.delete("/api/customers/999999/addresses/1", headers=headers).status_code == 404

    # Clients c1 et c2 pour conflits e-mail (staff PATCH et client PATCH /me)
    c1 = client.post(
        "/api/customers",
        headers=headers,
        json={
            "first_name": "Un",
            "last_name": "Test",
            "phone": "97770001",
            "email": "un.cov@example.com",
            "preferred_channel": "sms",
        },
    ).json()
    reg2 = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Deux",
            "last_name": "Test",
            "phone": "97770002",
            "email": "deux.cov@example.com",
            "password": "Password123!",
        },
    )
    cust2_headers = {"Authorization": f"Bearer {reg2.json()['access_token']}"}
    c2_id = client.get("/api/auth/customer/me", headers=cust2_headers).json()["id"]

    # Conflit e-mail sur PATCH staff et PATCH /me
    assert client.patch(f"/api/customers/{c2_id}", headers=headers, json={"email": "UN.COV@example.com"}).status_code == 409
    assert client.patch(f"/api/customers/{c2_id}", headers=headers, json={"preferred_channel": "email"}).status_code == 200
    assert client.patch("/api/customers/me", headers=cust2_headers, json={"email": "UN.COV@example.com"}).status_code == 409

    # Préférences vides / espaces / None sur PATCH /me + recommandations actives
    assert client.patch("/api/customers/me", headers=cust2_headers, json={"preferences": "   "}).status_code == 200
    assert client.patch("/api/customers/me", headers=cust2_headers, json={"preferences": None}).status_code == 200
    assert client.get("/api/customers/me/recommendations", headers=cust2_headers).status_code == 200

    # Adresses : 404 sur patch/delete inexistant, nettoyage espaces sur district/instructions, limite 20 adresses
    assert client.patch("/api/customers/me/addresses/999999", headers=cust2_headers, json={"city": "C"}).status_code == 404
    assert client.delete("/api/customers/me/addresses/999999", headers=cust2_headers).status_code == 404

    a = client.post(
        "/api/customers/me/addresses",
        headers=cust2_headers,
        json={"street": "Rue 1", "city": "Cotonou", "district": "   ", "instructions": "   "},
    )
    assert a.status_code == 201
    assert a.json()["district"] is None and a.json()["instructions"] is None
    aid = a.json()["id"]

    upd_a = client.patch(
        f"/api/customers/me/addresses/{aid}",
        headers=cust2_headers,
        json={"district": "Akpakpa", "instructions": None},
    )
    assert upd_a.status_code == 200 and upd_a.json()["district"] == "Akpakpa"

    # Remplissage jusqu'à MAX_CUSTOMER_ADDRESSES (20) -> la 21e renvoie 400
    for i in range(19):
        r = client.post(
            "/api/customers/me/addresses",
            headers=cust2_headers,
            json={"street": f"Rue {i + 2}", "city": "Cotonou"},
        )
        assert r.status_code == 201
    assert (
        client.post(
            "/api/customers/me/addresses",
            headers=cust2_headers,
            json={"street": "Rue 21", "city": "Cotonou"},
        ).status_code
        == 400
    )

    # Simulation IntegrityError sur PATCH /me, PATCH staff, POST/PATCH adresse -> 409
    orig_commit = Session.commit

    def _boom_integrity(self):
        raise IntegrityError("UPDATE ...", {}, Exception("UNIQUE constraint failed"))

    monkeypatch.setattr(Session, "commit", _boom_integrity)
    assert client.patch("/api/customers/me", headers=cust2_headers, json={"first_name": "Race"}).status_code == 409
    assert client.patch(f"/api/customers/{c1['id']}", headers=headers, json={"first_name": "Race"}).status_code == 409
    assert (
        client.post(f"/api/customers/{c1['id']}/addresses", headers=headers, json={"street": "R", "city": "C"}).status_code
        == 409
    )
    assert client.patch(f"/api/customers/me/addresses/{aid}", headers=cust2_headers, json={"city": "Calavi"}).status_code == 409
    monkeypatch.setattr(Session, "commit", orig_commit)

    # Suppression d'une adresse client
    assert client.delete(f"/api/customers/me/addresses/{aid}", headers=cust2_headers).status_code == 204

