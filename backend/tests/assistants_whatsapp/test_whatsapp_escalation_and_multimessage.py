"""Tests du socle asynchrone multi-messages et de l'escalade humaine WhatsApp.

Couvre :
- L'inscription explicite en base des destinataires d'escalade (API admin CRUD).
- Le silence automatique du bot après escalade, le relais des messages entrants,
  la réponse manuelle (/atelier repondre) et la réactivation (/atelier rendre + API).
- La reprise automatique du bot au bout de 10 h sans réactivation manuelle.
- L'agrégation multi-messages en une seule réponse (lot synchrone et temporisation).
"""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import secrets

from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import AssistantHumanHandoff, Notification
from app.modules.assistants_whatsapp import llm_orchestrator


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _post_wa_messages(client, phone: str, texts: list[str], secret: str) -> list[dict]:
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "contacts": [{"wa_id": phone, "profile": {"name": "Client Lot2"}}],
                            "messages": [
                                {
                                    "from": phone,
                                    "id": f"wamid.{secrets.token_hex(6)}",
                                    "type": "text",
                                    "text": {"body": txt},
                                }
                                for txt in texts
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
    return resp.json()["replies"]


def test_escalation_recipients_silence_relay_manual_resume_and_10h_auto_resume(client, monkeypatch):
    """Vérifie l'escalade vers destinataires en base, le silence du bot, la reprise manuelle et auto 10 h."""
    secret = "wa-lot2-secret-1"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.0)
    monkeypatch.setattr(settings, "WHATSAPP_HANDOFF_AUTO_RESUME_HOURS", 10)

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={"whatsapp_llm_enabled": False, "whatsapp_rule_assistant_enabled": True},
    )

    # Création d'un membre commercial inscrit comme destinataire d'escalade
    staff_resp = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Commercial Escalade",
            "email": "comm.esc@bakery-atelier.com",
            "phone": "+22997888888",
            "password": "Password123!",
            "role_codes": ["commercial"],
        },
    )
    assert staff_resp.status_code == 201, staff_resp.text
    staff_user_id = staff_resp.json()["id"]

    add_rec = client.post(
        "/api/assistant/escalation-recipients",
        headers=admin_headers,
        json={
            "user_id": staff_user_id,
            "notify_whatsapp": True,
            "notify_in_app": True,
            "is_active": True,
        },
    )
    assert add_rec.status_code == 200, add_rec.text
    assert add_rec.json()["user_id"] == staff_user_id

    listed = client.get("/api/assistant/escalation-recipients", headers=admin_headers).json()
    assert len(listed) == 1
    assert listed[0]["phone"] == "+22997888888"

    # 1. Le client demande un humain -> escalade créée + notification envoyée au destinataire inscrit
    customer_phone = "22997445566"
    r1 = _post_wa_messages(client, customer_phone, ["Je veux parler à un conseiller humain"], secret)
    assert len(r1) == 1
    assert r1[0]["intent"] == "human_escalation"
    assert r1[0]["data"]["auto_resume_hours"] == 10
    assert len(r1[0]["data"]["notified_recipients"]) == 1
    assert r1[0]["data"]["notified_recipients"][0]["user_id"] == staff_user_id

    # Vérification via GET /api/assistant/handoffs
    handoffs = client.get("/api/assistant/handoffs", headers=admin_headers).json()
    assert len(handoffs) == 1
    customer_id = handoffs[0]["customer_id"]

    # 2. Pendant la prise en charge humaine : 1 seul message doux puis silence complet si le client persiste
    r2 = _post_wa_messages(client, customer_phone, ["Allo vous êtes là ?"], secret)
    assert len(r2) == 1
    assert r2[0]["intent"] == "human_handoff_waiting"

    r2_persist = _post_wa_messages(client, customer_phone, ["Quelqu'un répond ?"], secret)
    assert r2_persist == []

    # 3. Le personnel répond au client via /atelier repondre puis réactive via /atelier rendre
    r_reply = _post_wa_messages(
        client,
        "22997888888",
        [f"/atelier repondre +{customer_phone} Bonjour, je prends en charge votre demande."],
        secret,
    )
    assert r_reply[0]["intent"] == "handoff_human_reply_sent"

    r_resume = _post_wa_messages(
        client,
        "22997888888",
        [f"/atelier rendre +{customer_phone}"],
        secret,
    )
    assert r_resume[0]["intent"] == "handoff_resumed"
    assert r_resume[0]["data"]["resumed_handoffs"] == 1

    # 4. Le bot répond de nouveau normalement
    r3 = _post_wa_messages(client, customer_phone, ["Quels sont vos horaires ?"], secret)
    assert len(r3) == 1
    assert r3[0]["intent"] == "delivery_and_info"

    # 5. Nouvelle escalade puis simulation de l'écoulement des 10 h -> reprise automatique du bot
    r4 = _post_wa_messages(client, customer_phone, ["J'ai une réclamation"], secret)
    assert r4[0]["intent"] == "human_escalation"

    db_gen = app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        handoff_row = db.scalar(
            select(AssistantHumanHandoff)
            .where(AssistantHumanHandoff.customer_id == customer_id, AssistantHumanHandoff.status == "active")
            .order_by(AssistantHumanHandoff.id.desc())
        )
        assert handoff_row is not None
        handoff_row.auto_resume_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    finally:
        db.close()

    r5 = _post_wa_messages(client, customer_phone, ["Quels sont vos horaires ?"], secret)
    assert len(r5) == 1
    assert r5[0]["intent"] == "delivery_and_info"

    # Suppression du destinataire d'escalade
    del_resp = client.delete(
        f"/api/assistant/escalation-recipients/{staff_user_id}",
        headers=admin_headers,
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] is True


def test_multimessage_aggregation_and_async_debounce(client, monkeypatch):
    """Vérifie l'agrégation de plusieurs messages consécutifs en une seule réponse et le mode debounce."""
    llm_orchestrator.llm_circuit_breaker.reset()
    secret = "wa-lot2-secret-2"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.0)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Pat Agg", "slug": "pat-agg"}
    ).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Citron", "slug": "tarte-agg", "base_price": "8000.00"},
    )
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Gâteau Chocolat", "slug": "gateau-agg", "base_price": "12000.00"},
    )
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={"whatsapp_llm_enabled": False, "whatsapp_rule_assistant_enabled": True},
    )

    # 1. Lot de 2 messages consécutifs du même client -> une seule réponse agrégée
    phone = "22997667788"
    replies = _post_wa_messages(
        client,
        phone,
        ["Bonjour, je voudrais passer une commande", "2 Tarte Citron et 1 Gateau Chocolat"],
        secret,
    )
    assert len(replies) == 1
    assert replies[0]["intent"] == "order_collecting_delivery"
    assert replies[0]["data"]["aggregated_messages_count"] == 2
    assert replies[0]["data"]["subtotal"] == 28000.0

    # 2. Mode asynchrone debounce (> 0 s) : le webhook répond 200 immédiatement et le worker traite en arrière-plan
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.05)
    phone_async = "22997990011"
    async_replies = _post_wa_messages(
        client,
        phone_async,
        ["Quels sont vos horaires ?"],
        secret,
    )
    # Le webhook répond 200 immédiatement (aucune réponse synchrone bloquante)
    assert async_replies == []

    # TestClient exécute BackgroundTasks avant de rendre la main : la notification de réponse est bien enregistrée
    db_gen = app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        notifs = list(
            db.scalars(select(Notification).where(Notification.title == "Réponse WhatsApp")).all()
        )
        assert any("Horaires" in n.message or "retrait" in n.message for n in notifs)
    finally:
        db.close()

