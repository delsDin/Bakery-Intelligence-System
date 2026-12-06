"""Tests : mémoire client persistante, historique dédié et base de connaissances.

Couvre :
- L'injection légère des seuls titres de fiches Markdown dans le prompt système initial.
- La consultation à la demande (action LLM consult_knowledge -> second appel ciblé avec l'extrait)
  et la réponse allergènes/conservation côté moteur métier.
- La mémorisation durable de préférences client (action remember_preference -> Customer.preferences)
  réinjectée aux tours suivants.
- La table dédiée assistant_conversation_messages, sa consultation par le personnel
  (GET /api/assistant/conversations/{customer_id}) et son effacement RGPD (DELETE).
"""

import hashlib
import hmac
import json
import secrets

from app.core.config import settings
from app.modules.assistants_whatsapp import llm_orchestrator


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _send_wa(client, phone: str, text: str, secret: str) -> dict:
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "contacts": [{"wa_id": phone, "profile": {"name": "Client Memoire"}}],
                            "messages": [
                                {
                                    "from": phone,
                                    "id": f"wamid.{secrets.token_hex(6)}",
                                    "type": "text",
                                    "text": {"body": text},
                                }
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
    replies = resp.json()["replies"]
    assert len(replies) == 1
    return replies[0]


def test_knowledge_on_demand_customer_memory_and_rgpd_erasure(client, monkeypatch):
    """Vérifie consult_knowledge à la demande, remember_preference, historique dédié et effacement RGPD."""
    llm_orchestrator.llm_circuit_breaker.reset()
    secret = "wa-lot4-secret-1"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={
            "whatsapp_llm_enabled": True,
            "whatsapp_rule_assistant_enabled": False,
            "whatsapp_llm_primary_provider": "gemini",
            "whatsapp_llm_fallback_order": "gemini",
        },
    )

    seen_prompts: list[str] = []

    def _mock_lot4_llm(
        provider: str,
        *,
        system_prompt: str,
        user_message: str,
        timeout_seconds: float = 8.0,
        history: list[dict[str, str]] | None = None,
    ):
        seen_prompts.append(system_prompt)
        low = user_message.lower()
        if "EXTRAIT DE LA BASE DE CONNAISSANCES" in system_prompt:
            return True, {
                "action": "chat",
                "reply": "Nos recettes standards sont sans gélatine porcine ni alcool, mais l'atelier manipule gluten et arachides.",
            }, None
        if "arachide" in low:
            return True, {
                "action": "remember_preference",
                "preference_category": "allergy",
                "preference_value": "Allergie aux arachides",
                "reply": "C'est bien noté : j'enregistre votre allergie aux arachides.",
            }, None
        if "allerg" in low or "halal" in low:
            return True, {"action": "consult_knowledge", "knowledge_topic": "allergenes halal"}, None
        return True, {"action": "chat", "reply": "Bonjour ! Ravi de vous retrouver."}, None

    monkeypatch.setattr(llm_orchestrator, "call_llm_provider", _mock_lot4_llm)

    phone = "22997910001"
    # 1. Question allergènes -> le 1er prompt n'a QUE les titres (pas le corps), le 2e appel reçoit l'extrait
    r1 = _send_wa(client, phone, "Vos gâteaux sont-ils halal et quels allergènes ?", secret)
    assert r1["intent"] == "knowledge_answer"
    assert "allergenes_et_ingredients" in r1["data"]["knowledge_slugs"]
    assert "Allergènes et ingrédients" in seen_prompts[0]
    assert "Aucune gélatine porcine" not in seen_prompts[0]
    assert "Aucune gélatine porcine" in seen_prompts[1]

    # 2. Mémorisation d'une préférence client durable
    r2 = _send_wa(client, phone, "Je suis allergique aux arachides", secret)
    assert r2["intent"] == "preference_remembered"
    assert "Allergie aux arachides" in r2["data"]["preferences"]["allergy"]
    customer_id = r2["customer_id"]

    # 3. Tour suivant -> le profil mémorisé apparaît automatiquement dans le prompt système
    r3 = _send_wa(client, phone, "Bonjour", secret)
    assert r3["intent"] == "llm_direct_reply"
    assert "Allergie aux arachides" in seen_prompts[-1]

    # 4. Consultation du fil persistant par le personnel via API
    conv_resp = client.get(f"/api/assistant/conversations/{customer_id}", headers=admin_headers)
    assert conv_resp.status_code == 200
    messages = conv_resp.json()
    assert len(messages) == 6  # 3 tours = 3 user + 3 assistant

    # 5. Effacement RGPD par l'admin
    del_resp = client.delete(f"/api/assistant/conversations/{customer_id}", headers=admin_headers)
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted_messages"] == 6
    assert del_resp.json()["preferences_cleared"] is True

    conv_after = client.get(f"/api/assistant/conversations/{customer_id}", headers=admin_headers).json()
    assert conv_after == []


def test_rule_based_knowledge_lookup_conservation(client, monkeypatch):
    """Vérifie que le moteur métier répond aussi depuis la base de connaissances Markdown."""
    secret = "wa-lot4-secret-2"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={"whatsapp_llm_enabled": False, "whatsapp_rule_assistant_enabled": True},
    )

    r = _send_wa(client, "22997910002", "Comment conserver mon gâteau au frigo ?", secret)
    assert r["intent"] == "knowledge_answer"
    assert "conservation_et_degustation" in r["data"]["knowledge_slugs"]
    assert "48 heures" in r["answer"]

