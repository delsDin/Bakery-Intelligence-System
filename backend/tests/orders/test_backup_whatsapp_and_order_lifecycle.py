"""Tests dédiés aux sauvegardes, à la fiabilité WhatsApp et au cycle des commandes.

Couvre les sauvegardes PostgreSQL/médias restaurables, l'idempotence wamid et
les statuts de livraison WhatsApp, la restitution des quotas promo/paiements/
stocks lors d'une annulation, et le blocage du démarrage de livraison avant
l'état prêt de la commande.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
import json
from pathlib import Path

from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import Notification, NotificationChannel
from app.modules.assistants_whatsapp import whatsapp_service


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


def _sign_meta(body_bytes: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()


def test_backup_restore_scripts_integrity_and_media_support():
    """Vérifie que les scripts de sauvegarde et restauration incluent --clean, médias et vérification."""
    scripts_dir = Path(__file__).resolve().parents[3] / "deployment" / "scripts"
    backup_txt = (scripts_dir / "backup_postgres.sh").read_text(encoding="utf-8")
    restore_txt = (scripts_dir / "restore_postgres.sh").read_text(encoding="utf-8")
    verify_path = scripts_dir / "verify_backup_restore.sh"

    assert "--clean" in backup_txt
    assert "--if-exists" in backup_txt
    assert "gzip -t" in backup_txt
    assert "bakery_media_" in backup_txt

    assert "gzip -t" in restore_txt
    assert "--media" in restore_txt

    assert verify_path.is_file()
    verify_txt = verify_path.read_text(encoding="utf-8")
    assert "CREATE DATABASE" in verify_txt
    assert "DROP DATABASE IF EXISTS" in verify_txt
    assert "trap cleanup EXIT" in verify_txt


def test_whatsapp_wamid_dedup_statuses_and_unsupported_media(client, monkeypatch):
    """Vérifie la déduplication wamid, la réponse média non supporté et les statuts Meta."""
    secret = "test-meta-secret-webhook"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_ENABLED", False)
    from tests.assistants_whatsapp._llm_test_helpers import enable_mocked_llm_passthrough

    admin_headers = _admin_headers(client)
    enable_mocked_llm_passthrough(client, admin_headers, monkeypatch)

    # 1. Message texte avec wamid : traité une seule fois malgré relivraison identique
    text_payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "contacts": [{"wa_id": "22997550011", "profile": {"name": "Amina Test"}}],
                            "messages": [
                                {
                                    "id": "wamid.DUP001",
                                    "from": "22997550011",
                                    "type": "text",
                                    "text": {"body": "Bonjour"},
                                }
                            ],
                        }
                    }
                ]
            }
        ]
    }
    raw = json.dumps(text_payload).encode("utf-8")
    sig = _sign_meta(raw, secret)

    r1 = client.post("/api/webhooks/whatsapp", content=raw, headers={"X-Hub-Signature-256": sig})
    assert r1.status_code == 200
    assert r1.json()["processed"] == 1

    r2 = client.post("/api/webhooks/whatsapp", content=raw, headers={"X-Hub-Signature-256": sig})
    assert r2.status_code == 200
    assert r2.json()["processed"] == 0

    # 2. Message non textuel (audio) : réponse polie dédiée
    audio_payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "contacts": [{"wa_id": "22997550011", "profile": {"name": "Amina Test"}}],
                            "messages": [
                                {
                                    "id": "wamid.VIDEO001",
                                    "from": "22997550011",
                                    "type": "video",
                                }
                            ],
                        }
                    }
                ]
            }
        ]
    }
    raw_audio = json.dumps(audio_payload).encode("utf-8")
    r_audio = client.post(
        "/api/webhooks/whatsapp",
        content=raw_audio,
        headers={"X-Hub-Signature-256": _sign_meta(raw_audio, secret)},
    )
    assert r_audio.status_code == 200
    assert r_audio.json()["processed"] == 1
    assert r_audio.json()["replies"][0]["intent"] == "unsupported_media"

    # 3. Webhook de statut Meta (failed) mettant à jour la notification et son motif d'erreur
    db_gen = app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        notif = Notification(
            channel=NotificationChannel.WHATSAPP,
            title="Test sortant",
            message="Votre commande est prête",
            status="envoye",
            external_message_id="wamid.OUT999",
        )
        db.add(notif)
        db.commit()
        notif_id = notif.id
    finally:
        db.close()

    status_payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "statuses": [
                                {
                                    "id": "wamid.OUT999",
                                    "status": "failed",
                                    "errors": [{"code": 131047, "title": "Re-engagement message"}],
                                }
                            ]
                        }
                    }
                ]
            }
        ]
    }
    raw_st = json.dumps(status_payload).encode("utf-8")
    r_st = client.post(
        "/api/webhooks/whatsapp",
        content=raw_st,
        headers={"X-Hub-Signature-256": _sign_meta(raw_st, secret)},
    )
    assert r_st.status_code == 200

    db_gen2 = app.dependency_overrides[get_db]()
    db2 = next(db_gen2)
    try:
        updated_notif = db2.get(Notification, notif_id)
        assert updated_notif is not None
        assert updated_notif.status == "echec"
        assert updated_notif.error_detail is not None
        assert "131047" in updated_notif.error_detail
    finally:
        db2.close()

    # 4. Vérification de dispatch_whatsapp_and_update_status en mode échec réseau
    def _fake_session_factory():
        gen = app.dependency_overrides[get_db]()
        session = next(gen)

        class _Ctx:
            def __enter__(self):
                return session

            def __exit__(self, exc_type, exc, tb):
                session.close()

        return _Ctx()

    monkeypatch.setattr(
        whatsapp_service,
        "dispatch_whatsapp_http",
        lambda phone, message, max_retries=2: (False, None, "Timeout reseau Meta"),
    )
    ok = whatsapp_service.dispatch_whatsapp_and_update_status(
        notification_id=notif_id,
        phone="+22997550011",
        message="Relance",
        session_factory=_fake_session_factory,
    )
    assert ok is False

    db_gen3 = app.dependency_overrides[get_db]()
    db3 = next(db_gen3)
    try:
        refreshed = db3.scalar(select(Notification).where(Notification.id == notif_id))
        assert refreshed is not None
        assert refreshed.status == "echec"
        assert refreshed.error_detail == "Timeout reseau Meta"
    finally:
        db3.close()


def test_order_cancellation_refunds_payments_promo_quota_and_restocks(client):
    """Vérifie la restitution du coupon, le remboursement paiement et la réintégration stock sur annulation."""
    headers = _admin_headers(client)

    cat_id = client.post(
        "/api/categories",
        headers=headers,
        json={"name": "Gâteaux P0", "slug": "gateaux-p0"},
    ).json()["id"]

    ing = client.post(
        "/api/recipes/ingredients",
        headers=headers,
        json={"name": "Chocolat P0", "unit": "kg", "unit_cost": "5000", "current_stock": "10.000"},
    ).json()
    ing_id = ing["id"]

    prod = client.post(
        "/api/products",
        headers=headers,
        json={
            "category_id": cat_id,
            "name": "Fondant P0",
            "slug": "fondant-p0",
            "base_price": "10000",
            "min_prep_hours": 0,
        },
    ).json()
    prod_id = prod["id"]

    assert client.post(
        "/api/recipes",
        headers=headers,
        json={"product_id": prod_id, "yield_quantity": 1, "items": [{"ingredient_id": ing_id, "quantity": "2.000"}]},
    ).status_code == 201

    now = datetime.now(timezone.utc)
    promo = client.post(
        "/api/promotions",
        headers=headers,
        json={
            "name": "Coupon Unique P0",
            "code": "UNIQUEP0",
            "discount_type": "fixed",
            "discount_value": "2000",
            "max_uses": 1,
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=3)).isoformat(),
        },
    ).json()
    assert promo["max_uses"] == 1

    cust_id = client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Eric", "last_name": "P0", "phone": "+22997661122"},
    ).json()["id"]

    order = client.post(
        "/api/orders",
        headers=headers,
        json={
            "customer_id": cust_id,
            "channel": "web",
            "reception_mode": "retrait",
            "promotion_code": "UNIQUEP0",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    ).json()
    order_id = order["id"]
    assert Decimal(order["total_amount"]) == Decimal("8000.00")

    pay = client.post(
        "/api/payments",
        headers=headers,
        json={"order_id": order_id, "amount": "8000", "method": "especes", "status": "confirme"},
    )
    assert pay.status_code == 201

    assert client.patch(f"/api/orders/{order_id}/status", headers=headers, json={"status": "confirmee"}).status_code == 200
    assert client.patch(
        f"/api/orders/{order_id}/status",
        headers=headers,
        json={"status": "en_preparation", "auto_deduct_stock": True},
    ).status_code == 200

    # Vérifie que 2 kg ont bien été déduits (10 -> 8)
    ings_after_deduct = client.get("/api/recipes/ingredients", headers=headers).json()
    choc = next(i for i in ings_after_deduct if i["id"] == ing_id)
    assert Decimal(choc["current_stock"]) == Decimal("8.000")

    # Annulation avec réintégration stock
    cancelled = client.patch(
        f"/api/orders/{order_id}/status",
        headers=headers,
        json={"status": "annulee", "restock_on_cancel": True},
    )
    assert cancelled.status_code == 200
    c_body = cancelled.json()
    assert Decimal(c_body["paid_amount"]) == Decimal("0.00")
    assert Decimal(c_body["balance_due"]) == Decimal("0.00")
    assert c_body["payments"][0]["status"] == "rembourse"

    # Stock réintégré à 10 kg
    ings_after_cancel = client.get("/api/recipes/ingredients", headers=headers).json()
    choc2 = next(i for i in ings_after_cancel if i["id"] == ing_id)
    assert Decimal(choc2["current_stock"]) == Decimal("10.000")

    # Le coupon max_uses=1 a été restitué et peut être réutilisé sur une nouvelle commande
    order2 = client.post(
        "/api/orders",
        headers=headers,
        json={
            "customer_id": cust_id,
            "channel": "web",
            "reception_mode": "retrait",
            "promotion_code": "UNIQUEP0",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert order2.status_code == 201
    assert Decimal(order2.json()["discount_amount"]) == Decimal("2000.00")


def test_delivery_start_blocked_until_order_is_ready(client):
    """Empêche le démarrage d'une livraison tant que la commande n'est pas prête ou si elle est annulée."""
    headers = _admin_headers(client)

    cat_id = client.post(
        "/api/categories",
        headers=headers,
        json={"name": "Livraison P0", "slug": "livraison-p0"},
    ).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=headers,
        json={
            "category_id": cat_id,
            "name": "Cake P0",
            "slug": "cake-p0",
            "base_price": "7000",
            "min_prep_hours": 0,
        },
    ).json()["id"]
    cust_id = client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Sara", "last_name": "P0", "phone": "+22997663344"},
    ).json()["id"]

    order = client.post(
        "/api/orders",
        headers=headers,
        json={
            "customer_id": cust_id,
            "channel": "web",
            "reception_mode": "livraison",
            "delivery": {
                "recipient_name": "Sara P0",
                "recipient_phone": "+22997663344",
                "address": "Cotonou Cadjehoun",
            },
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    ).json()
    order_id = order["id"]
    delivery_id = order["delivery"]["id"]

    # Refusé sur nouvelle, confirmee et en_preparation
    assert client.post(f"/api/deliveries/{delivery_id}/start", headers=headers).status_code == 400
    assert client.patch(f"/api/orders/{order_id}/status", headers=headers, json={"status": "confirmee"}).status_code == 200
    assert client.post(f"/api/deliveries/{delivery_id}/start", headers=headers).status_code == 400
    assert client.patch(f"/api/orders/{order_id}/status", headers=headers, json={"status": "en_preparation"}).status_code == 200
    assert client.post(f"/api/deliveries/{delivery_id}/start", headers=headers).status_code == 400

    # Autorisé dès que la commande est prête
    assert client.patch(f"/api/orders/{order_id}/status", headers=headers, json={"status": "prete"}).status_code == 200
    assert client.post(f"/api/deliveries/{delivery_id}/start", headers=headers).status_code == 200

    # Commande annulée : démarrage livraison refusé (400)
    order_cancel = client.post(
        "/api/orders",
        headers=headers,
        json={
            "customer_id": cust_id,
            "channel": "web",
            "reception_mode": "livraison",
            "delivery": {
                "recipient_name": "Sara P0",
                "recipient_phone": "+22997663344",
                "address": "Cotonou Cadjehoun",
            },
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    ).json()
    assert client.patch(
        f"/api/orders/{order_cancel['id']}/status",
        headers=headers,
        json={"status": "annulee"},
    ).status_code == 200
    assert client.post(f"/api/deliveries/{order_cancel['delivery']['id']}/start", headers=headers).status_code == 400

