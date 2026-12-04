"""Tests de l'orchestrateur WhatsApp hybride multi-LLM, coupe-circuit et bascule.

Couvre la bascule automatique en cascade entre fournisseurs LLM (Gemini -> OpenAI),
la bascule manuelle via /api/settings et /atelier utiliser llm, l'ouverture et la
réinitialisation du coupe-circuit, le repli transparent vers l'assistant métier
intégré, le mode IA seule et la désactivation complète des réponses automatiques.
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


def _post_wa(client, phone: str, text: str, secret: str) -> list[dict]:
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "contacts": [{"wa_id": phone, "profile": {"name": "Client Hybride"}}],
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
    return resp.json()["replies"]


def test_multi_llm_automatic_failover_and_manual_switch(client, monkeypatch):
    """Vérifie la bascule automatique Gemini -> OpenAI et la bascule manuelle par l'admin."""
    llm_orchestrator.llm_circuit_breaker.reset()
    secret = "wa-hybrid-secret-1"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "fake-openai-key")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "CUSTOM_LLM_API_KEY", "")

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Admin téléphone pour tester /atelier utiliser llm
    client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Admin Hybride",
            "email": "admin.hyb@bakery-atelier.com",
            "phone": "+22997333333",
            "password": "Password123!",
            "role_codes": ["admin"],
        },
    )

    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Pat Hyb", "slug": "pat-hyb"}
    ).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Citron", "slug": "tarte-hyb", "base_price": "5000.00"},
    )

    # Activation mode hybride avec Gemini principal et OpenAI en secours
    upd = client.patch(
        "/api/settings",
        headers=admin_headers,
        json={
            "whatsapp_llm_enabled": True,
            "whatsapp_rule_assistant_enabled": True,
            "whatsapp_llm_primary_provider": "gemini",
            "whatsapp_llm_fallback_order": "gemini,openai",
            "whatsapp_llm_timeout_seconds": 6,
        },
    )
    assert upd.status_code == 200, upd.text

    called: list[str] = []

    def _mock_llm(provider: str, *, system_prompt: str, user_message: str, timeout_seconds: float = 8.0):
        called.append(provider)
        if provider == "gemini":
            return False, None, "HTTP 429"
        return True, {"normalized_command": "Je veux commander 2 Tarte Citron", "direct_reply": None}, None

    monkeypatch.setattr(llm_orchestrator, "call_llm_provider", _mock_llm)

    replies = _post_wa(client, "22997004455", "slt je voudrai 2 tarte o citron stp", secret)
    assert len(replies) == 1
    assert called == ["gemini", "openai"]
    assert replies[0]["intent"] == "order_collecting_delivery"
    assert replies[0]["data"]["engine_used"] == "llm"
    assert replies[0]["data"]["llm_provider"] == "openai"
    assert replies[0]["data"]["subtotal"] == 10000.0

    # Vérification du statut moteur via l'API admin
    st = client.get("/api/assistant/engine-status", headers=admin_headers)
    assert st.status_code == 200
    body = st.json()
    assert body["active_mode"] == "hybrid_auto"
    assert body["metrics"]["llm_provider_switches_total"] == 1
    assert body["metrics"]["last_provider_used"] == "openai"

    # Bascule manuelle du fournisseur principal depuis WhatsApp par l'admin
    switch_replies = _post_wa(client, "22997333333", "/atelier utiliser llm openai", secret)
    assert switch_replies[0]["intent"] == "assistant_engine_status"
    assert switch_replies[0]["data"]["primary_provider"] == "openai"


def test_circuit_breaker_and_automatic_fallback_to_business_assistant(client, monkeypatch):
    """Vérifie le repli automatique sur l'assistant métier et l'ouverture/reset du coupe-circuit."""
    llm_orchestrator.llm_circuit_breaker.reset()
    secret = "wa-hybrid-secret-2"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "CUSTOM_LLM_API_KEY", "")

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={
            "whatsapp_llm_enabled": True,
            "whatsapp_rule_assistant_enabled": True,
            "whatsapp_llm_primary_provider": "gemini",
            "whatsapp_llm_fallback_order": "gemini",
        },
    )

    attempts = 0

    def _always_fail(provider: str, *, system_prompt: str, user_message: str, timeout_seconds: float = 8.0):
        nonlocal attempts
        attempts += 1
        return False, None, "HTTP 503"

    monkeypatch.setattr(llm_orchestrator, "call_llm_provider", _always_fail)

    # 3 échecs consécutifs -> bascule transparente sur l'assistant métier et ouverture du circuit
    for _ in range(3):
        replies = _post_wa(client, "22997006677", "Quels sont vos horaires ?", secret)
        assert replies[0]["intent"] == "delivery_and_info"
        assert replies[0]["data"]["engine_used"] == "rule_based_fallback"
    assert attempts == 3

    # 4e appel : le circuit est ouvert -> aucun nouvel appel réseau LLM, bascule immédiate
    replies_4 = _post_wa(client, "22997006677", "Quels sont vos horaires ?", secret)
    assert replies_4[0]["data"]["engine_used"] == "rule_based_fallback"
    assert attempts == 3

    st = client.get("/api/assistant/engine-status", headers=admin_headers).json()
    assert st["providers"]["gemini"]["state"] == "open"
    assert st["metrics"]["rule_fallbacks_total"] == 4

    # Réinitialisation manuelle des coupe-circuits
    reset_resp = client.post("/api/assistant/engine-reset-circuits", headers=admin_headers)
    assert reset_resp.status_code == 200
    assert reset_resp.json()["providers"]["gemini"]["state"] == "closed"


def test_admin_toggles_llm_only_and_both_disabled_modes(client, monkeypatch):
    """Vérifie le mode IA seule (sans repli métier) et la désactivation complète des deux moteurs."""
    llm_orchestrator.llm_circuit_breaker.reset()
    secret = "wa-hybrid-secret-3"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    monkeypatch.setattr(
        llm_orchestrator,
        "call_llm_provider",
        lambda *args, **kwargs: (False, None, "timeout"),
    )

    # Mode IA seule avec API en panne -> message poli d'indisponibilité
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={"whatsapp_llm_enabled": True, "whatsapp_rule_assistant_enabled": False},
    )
    replies = _post_wa(client, "22997008899", "Bonjour", secret)
    assert len(replies) == 1
    assert replies[0]["intent"] == "assistant_unavailable"

    # Les deux moteurs désactivés -> aucune réponse automatique (prise en charge humaine)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={"whatsapp_llm_enabled": False, "whatsapp_rule_assistant_enabled": False},
    )
    replies_off = _post_wa(client, "22997008899", "Bonjour", secret)
    assert replies_off == []

