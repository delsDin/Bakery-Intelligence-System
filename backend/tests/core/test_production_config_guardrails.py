"""Tests des garde-fous de configuration en production et du blocage du repli simulé.

Vérifie que Settings rejette en production les secrets par défaut, DEBUG=true,
les origines CORS locales ou jokers, ainsi que tout service externe activé sans
configuration complète, et que Mobile Money et les notifications ne basculent
jamais silencieusement en mode simulé en production.
"""

from contextlib import contextmanager

import pytest
from pydantic import ValidationError

from app.core.config import (
    DEFAULT_ADMIN_PASSWORD,
    DEFAULT_SECRET_KEY,
    DEFAULT_WHATSAPP_VERIFY_TOKEN,
    Settings,
    settings,
)
from app.core.database import get_db
from app.main import app
from app.models import NotificationChannel
from app.modules.customers import notification_service

VALID_PROD_KWARGS = {
    "_env_file": None,
    "ENVIRONMENT": "production",
    "DEBUG": False,
    "SECRET_KEY": "A" * 40,
    "DEFAULT_ADMIN_PASSWORD": "AdminProdStrongPassword2026!",
    "CORS_ORIGINS": "https://atelier.example.com,https://admin.example.com",
}


@contextmanager
def _test_db():
    gen = app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        yield db
    finally:
        try:
            next(gen)
        except StopIteration:
            pass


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


def test_production_settings_reject_defaults_and_incomplete_external_services():
    """Valide l'ensemble des garde-fous de démarrage de Settings en production."""
    valid_cfg = Settings(**VALID_PROD_KWARGS)
    assert valid_cfg.is_production is True

    # DEBUG=true interdit
    with pytest.raises(ValidationError):
        Settings(**{**VALID_PROD_KWARGS, "DEBUG": True})

    # SECRET_KEY par défaut ou trop courte
    with pytest.raises(ValidationError):
        Settings(**{**VALID_PROD_KWARGS, "SECRET_KEY": DEFAULT_SECRET_KEY})
    with pytest.raises(ValidationError):
        Settings(**{**VALID_PROD_KWARGS, "SECRET_KEY": "short-key"})

    # Mot de passe admin par défaut ou trop court
    with pytest.raises(ValidationError):
        Settings(**{**VALID_PROD_KWARGS, "DEFAULT_ADMIN_PASSWORD": DEFAULT_ADMIN_PASSWORD})
    with pytest.raises(ValidationError):
        Settings(**{**VALID_PROD_KWARGS, "DEFAULT_ADMIN_PASSWORD": "TooShort1!"})

    # CORS_ORIGINS vide, wildcard ou local
    for bad_cors in ("", "*", "https://atelier.example.com,http://localhost:5173", "http://127.0.0.1:3000"):
        with pytest.raises(ValidationError):
            Settings(**{**VALID_PROD_KWARGS, "CORS_ORIGINS": bad_cors})

    # WhatsApp activé sans secrets ou avec verify_token par défaut
    with pytest.raises(ValidationError):
        Settings(**{**VALID_PROD_KWARGS, "WHATSAPP_ENABLED": True})
    with pytest.raises(ValidationError):
        Settings(
            **{
                **VALID_PROD_KWARGS,
                "WHATSAPP_ENABLED": True,
                "WHATSAPP_APP_SECRET": "wa-app-secret",
                "WHATSAPP_ACCESS_TOKEN": "wa-token",
                "WHATSAPP_PHONE_NUMBER_ID": "123456",
                "WHATSAPP_VERIFY_TOKEN": DEFAULT_WHATSAPP_VERIFY_TOKEN,
            }
        )

    # Email activé sans hôte SMTP, sans API HTTP ou avec domaine .local
    with pytest.raises(ValidationError):
        Settings(**{**VALID_PROD_KWARGS, "EMAIL_ENABLED": True, "EMAIL_PROVIDER": "smtp"})
    with pytest.raises(ValidationError):
        Settings(
            **{
                **VALID_PROD_KWARGS,
                "EMAIL_ENABLED": True,
                "EMAIL_PROVIDER": "smtp",
                "SMTP_HOST": "smtp.example.com",
                "EMAIL_FROM": "no-reply@bakery.local",
            }
        )
    with pytest.raises(ValidationError):
        Settings(
            **{
                **VALID_PROD_KWARGS,
                "EMAIL_ENABLED": True,
                "EMAIL_PROVIDER": "http_api",
                "EMAIL_FROM": "no-reply@example.com",
            }
        )

    # SMS activé sans URL ou clé
    with pytest.raises(ValidationError):
        Settings(**{**VALID_PROD_KWARGS, "SMS_ENABLED": True})

    # Mobile Money activé sans URL, clé ou secret webhook
    with pytest.raises(ValidationError):
        Settings(**{**VALID_PROD_KWARGS, "MOBILE_MONEY_ENABLED": True})
    with pytest.raises(ValidationError):
        Settings(
            **{
                **VALID_PROD_KWARGS,
                "MOBILE_MONEY_ENABLED": True,
                "MOBILE_MONEY_API_URL": "https://api.momo.example.com/pay",
                "MOBILE_MONEY_API_KEY": "live-key",
                "MOBILE_MONEY_WEBHOOK_SECRET": "",
            }
        )

    # Configuration complète avec tous les services externes activés acceptée
    full_prod = Settings(
        **{
            **VALID_PROD_KWARGS,
            "WHATSAPP_ENABLED": True,
            "WHATSAPP_APP_SECRET": "wa-app-secret",
            "WHATSAPP_ACCESS_TOKEN": "wa-access-token",
            "WHATSAPP_PHONE_NUMBER_ID": "99887766",
            "WHATSAPP_VERIFY_TOKEN": "custom-verify-token-prod",
            "EMAIL_ENABLED": True,
            "EMAIL_PROVIDER": "smtp",
            "SMTP_HOST": "smtp.example.com",
            "EMAIL_FROM": "atelier@example.com",
            "SMS_ENABLED": True,
            "SMS_API_URL": "https://sms.example.com/send",
            "SMS_API_KEY": "sms-live-key",
            "MOBILE_MONEY_ENABLED": True,
            "MOBILE_MONEY_API_URL": "https://pay.example.com/initiate",
            "MOBILE_MONEY_API_KEY": "mm-live-key",
            "MOBILE_MONEY_WEBHOOK_SECRET": "mm-webhook-secret",
        }
    )
    assert full_prod.MOBILE_MONEY_ENABLED is True


def test_production_disables_silent_simulation_for_mobile_money_and_notifications(client, monkeypatch):
    """Vérifie qu'aucun service externe ne simule silencieusement un succès en production."""
    admin_headers = _admin_headers(client)

    # Création d'un produit et d'une commande invitée
    cat_id = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": "Cat ProdGuard", "slug": "cat-prodguard"},
    ).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat_id,
            "name": "Cake ProdGuard",
            "slug": "cake-prodguard",
            "base_price": "4000.00",
        },
    ).json()["id"]
    order_resp = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Client",
            "guest_last_name": "Prod",
            "guest_phone": "+2250701020388",
            "reception_mode": "retrait",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert order_resp.status_code == 201
    order_id = order_resp.json()["id"]

    # Bascule en mode production avec services externes non activés
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "MOBILE_MONEY_ENABLED", False)
    monkeypatch.setattr(settings, "EMAIL_ENABLED", False)
    monkeypatch.setattr(settings, "SMS_ENABLED", False)
    monkeypatch.setattr(settings, "WHATSAPP_ENABLED", False)

    # Statut Mobile Money : desactive (jamais simule)
    mm_status = client.get("/api/payments/mobile-money/status", headers=admin_headers)
    assert mm_status.status_code == 200
    assert mm_status.json()["mode"] == "desactive"

    # Initiation Mobile Money refusée en 503 (jamais d'URL pay.simulated.local)
    mm_init = client.post(
        "/api/payments/mobile-money/initiate",
        headers=admin_headers,
        json={"order_id": order_id, "phone_number": "+2250701020388"},
    )
    assert mm_init.status_code == 503

    # Statut des canaux notifications : desactive pour les canaux externes
    ch_status = client.get("/api/notifications/channels-status", headers=admin_headers)
    assert ch_status.status_code == 200
    channels = ch_status.json()
    assert channels["in_app"]["mode"] == "live"
    assert channels["email"]["mode"] == "desactive"
    assert channels["sms"]["mode"] == "desactive"
    assert channels["whatsapp"]["mode"] == "desactive"

    # Envoi direct sur un canal désactivé en production -> statut echec (pas simule)
    with _test_db() as db:
        notif = notification_service.send_notification(
            db,
            channel=NotificationChannel.SMS,
            title="Test Prod",
            message="Message test",
            recipient_phone="+2250701020388",
        )
        assert notif.status == "echec"
        assert notif.error_detail is not None
        assert "production" in notif.error_detail.lower()

