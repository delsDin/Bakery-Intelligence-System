"""Tests P1 du module customers : normalisation E.164, anti-500, outbox post-commit et AuditLog."""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models import AuditLog, Customer, Notification, NotificationChannel
from app.modules.customers import notification_service


def _admin_headers(client) -> dict[str, str]:
    resp = client.post(
        "/api/auth/staff/login",
        json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": settings.DEFAULT_ADMIN_PASSWORD},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_p1_e164_phone_normalization_and_no_500_on_duplicates_or_nulls(client, monkeypatch):
    """Vérifie la normalisation E.164 canonique, le 409 sur doublon e-mail/téléphone et le 422 sur null explicite."""
    headers = _admin_headers(client)

    # 1. Numéro local sans indicatif -> stocké en E.164 (+229...)
    c1 = client.post(
        "/api/customers",
        headers=headers,
        json={
            "first_name": "Benoit",
            "last_name": "Local",
            "phone": "97 00 11 22",
            "email": "Benoit.Local@Example.com",
        },
    )
    assert c1.status_code == 201
    c1_body = c1.json()
    assert c1_body["phone"] == "+22997001122"
    assert c1_body["email"] == "benoit.local@example.com"
    c1_id = c1_body["id"]

    # Toute variante du même numéro (avec +, 229, 00229) renvoie 409 Conflict
    for variant in ("+229 97 00 11 22", "22997001122", "00229-97-00-11-22"):
        dup = client.post(
            "/api/customers",
            headers=headers,
            json={"first_name": "Autre", "last_name": "Test", "phone": variant},
        )
        assert dup.status_code == 409

    # Numéro étranger conservé avec son propre indicatif
    foreign = client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Claire", "last_name": "Paris", "phone": "+33 6 12 34 56 78"},
    )
    assert foreign.status_code == 201
    assert foreign.json()["phone"] == "+33612345678"

    # 2. Doublon e-mail insensible à la casse -> 409 (et non 500)
    dup_email = client.post(
        "/api/customers",
        headers=headers,
        json={
            "first_name": "Autre",
            "last_name": "Mail",
            "phone": "+22997001199",
            "email": "BENOIT.LOCAL@example.com",
        },
    )
    assert dup_email.status_code == 409

    # 3. Null explicites et chaînes vides sur PATCH staff -> 422 (et non 500)
    assert client.patch(f"/api/customers/{c1_id}", headers=headers, json={"first_name": None}).status_code == 422
    assert client.patch(f"/api/customers/{c1_id}", headers=headers, json={"is_active": None}).status_code == 422
    assert client.patch(f"/api/customers/{c1_id}", headers=headers, json={"first_name": "   "}).status_code == 422

    # 4. Null explicite sur PATCH /api/customers/me -> 422 (et non 500)
    reg = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Self", "last_name": "User", "phone": "97004455", "password": "Password123!"},
    )
    assert reg.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    assert client.patch("/api/customers/me", headers=cust_headers, json={"last_name": None}).status_code == 422
    assert client.patch("/api/customers/me", headers=cust_headers, json={"last_name": ""}).status_code == 422

    # 5. IntegrityError concurrent sur POST /api/customers -> 409
    orig_commit = Session.commit

    def _boom_integrity(self):
        raise IntegrityError("INSERT INTO customers ...", {}, Exception("UNIQUE constraint failed"))

    monkeypatch.setattr(Session, "commit", _boom_integrity)
    resp_race = client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Race", "last_name": "Test", "phone": "+22997009988"},
    )
    monkeypatch.setattr(Session, "commit", orig_commit)
    assert resp_race.status_code == 409


def test_p1_post_commit_outbox_rollback_safety_and_audit_logs(client, monkeypatch):
    """Vérifie le dispatch strictement post-commit (annulé sur rollback), la résilience exception et AuditLog."""
    headers = _admin_headers(client)

    # 1. Création + modification client + envoi manuel -> entrées AuditLog créées
    c = client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Audit", "last_name": "Client", "phone": "97005566"},
    ).json()
    cid = c["id"]
    assert client.patch(f"/api/customers/{cid}", headers=headers, json={"notes": "VIP"}).status_code == 200
    assert (
        client.post(
            "/api/notifications",
            headers=headers,
            json={"customer_id": cid, "channel": "in_app", "title": "Info", "message": "Bienvenue"},
        ).status_code
        == 201
    )

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        actions = set(db.scalars(select(AuditLog.action)).all())
        assert "create_customer" in actions
        assert "update_customer" in actions
        assert "send_notification_manual" in actions

        # 2. Outbox post-commit : rien n'est envoyé avant commit, et rollback annule l'envoi
        sent: list[str] = []
        monkeypatch.setattr(settings, "SMS_ENABLED", True)
        monkeypatch.setattr(settings, "SMS_API_URL", "https://sms.test/send")
        monkeypatch.setattr(settings, "SMS_API_KEY", "test-sms-key")
        monkeypatch.setattr(
            notification_service,
            "dispatch_sms_http",
            lambda to_phone, body: (sent.append(body) or True, "sms_outbox_1", None),
        )

        cust_row = db.get(Customer, cid)
        assert cust_row is not None

        # Transaction annulée -> 0 SMS envoyé
        n_rb = notification_service.send_notification(
            db,
            channel=NotificationChannel.SMS,
            title="Rollback",
            message="Ne doit pas partir",
            customer=cust_row,
            commit=False,
        )
        assert n_rb.status == "en_cours"
        assert sent == []
        db.rollback()
        assert sent == []

        # Transaction validée -> SMS envoyé strictement après commit et statut passe à 'envoye'
        n_ok = notification_service.send_notification(
            db,
            channel=NotificationChannel.SMS,
            title="Commit",
            message="Part apres commit",
            customer=cust_row,
            commit=False,
        )
        assert sent == []
        db.commit()
        assert sent == ["Part apres commit"]
        db.refresh(n_ok)
        assert n_ok.status == "envoye"

        # 3. Exception imprévue dans le provider -> statut 'echec' (jamais bloqué en_cours)
        def _crash_sms(to_phone, body):
            raise RuntimeError("socket exploded")

        monkeypatch.setattr(notification_service, "dispatch_sms_http", _crash_sms)
        n_err = notification_service.send_notification(
            db,
            channel=NotificationChannel.SMS,
            title="Crash",
            message="Test crash",
            customer=cust_row,
            commit=True,
        )
        assert n_err.status == "echec"
        assert n_err.error_detail is not None and "RuntimeError" in n_err.error_detail
    finally:
        db.close()

