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


def test_llm_conversation_memory_structured_actions_and_side_question(client, monkeypatch):
    """Vérifie la mémoire glissante, le contexte de session, le multi-produits et les digressions."""
    llm_orchestrator.llm_circuit_breaker.reset()
    secret = "wa-hybrid-secret-4"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "CUSTOM_LLM_API_KEY", "")

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Pat Mem", "slug": "pat-mem"}
    ).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Citron", "slug": "tarte-mem", "base_price": "8000.00"},
    )
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Gâteau Chocolat", "slug": "gateau-mem", "base_price": "12000.00"},
    )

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

    captured_calls: list[dict] = []

    def _mock_conversational_llm(
        provider: str,
        *,
        system_prompt: str,
        user_message: str,
        timeout_seconds: float = 8.0,
        history: list[dict[str, str]] | None = None,
    ):
        captured_calls.append(
            {
                "system_prompt": system_prompt,
                "user_message": user_message,
                "history": list(history or []),
            }
        )
        msg = user_message.lower()
        if msg == "bonjour":
            return True, {"action": "chat", "reply": "Bonjour ! Bienvenue à l'atelier, comment puis-je vous aider ?"}, None
        if "tarte citron" in msg and "gateau" in msg:
            return True, {
                "action": "set_cart",
                "items": [
                    {"product_name": "Tarte Citron", "quantity": 2},
                    {"product_name": "Gâteau Chocolat", "quantity": 1},
                ],
                "reply": "Parfait, je prépare cela.",
            }, None
        if msg == "livraison":
            return True, {"action": "set_delivery", "reception_mode": "livraison"}, None
        if "cadjehoun" in msg:
            return True, {"action": "set_address", "address": user_message}, None
        if "suk lol" in msg:
            return True, {"action": "set_customer_name", "customer_name": "Suk Lol"}, None
        if "promo" in msg:
            return True, {"action": "query_promos"}, None
        if msg == "même":
            return True, {"action": "set_phone", "use_same_phone": True}, None
        if msg == "oui":
            return True, {"action": "confirm_order"}, None
        return True, {"action": "chat", "reply": "Je reste à votre écoute pour votre commande."}, None

    monkeypatch.setattr(llm_orchestrator, "call_llm_provider", _mock_conversational_llm)

    phone = "22953024367"
    r1 = _post_wa(client, phone, "Bonjour", secret)[0]
    assert r1["intent"] == "llm_direct_reply"
    assert captured_calls[-1]["history"] == []

    r2 = _post_wa(client, phone, "Deux TARTE CITRON 1 gateau chocolat", secret)[0]
    assert r2["intent"] == "order_collecting_delivery"
    assert r2["data"]["subtotal"] == 28000.0
    assert len(r2["data"]["items"]) == 2
    assert len(captured_calls[-1]["history"]) == 2

    r3 = _post_wa(client, phone, "livraison", secret)[0]
    assert r3["intent"] == "order_collecting_address"
    assert "collecting_delivery" in captured_calls[-1]["system_prompt"]

    r4 = _post_wa(client, phone, "Cotonou Cadjehoun rue 4", secret)[0]
    assert r4["intent"] == "order_collecting_customer_name"
    assert "collecting_address" in captured_calls[-1]["system_prompt"]

    r5 = _post_wa(client, phone, "Mon nom est Suk Lol", secret)[0]
    assert r5["intent"] == "order_collecting_phone"
    assert "collecting_customer_name" in captured_calls[-1]["system_prompt"]

    # Digression promo pendant la collecte du numéro : réponse promo + rappel de l'étape en cours
    r6 = _post_wa(client, phone, "Je veux promo", secret)[0]
    assert r6["intent"] == "promotions"
    assert "Pour poursuivre votre commande" in r6["answer"]
    assert "collecting_phone" in captured_calls[-1]["system_prompt"]

    r7 = _post_wa(client, phone, "même", secret)[0]
    assert r7["intent"] == "order_awaiting_confirmation"
    assert r7["data"]["contact_phone"] == "+22953024367"
    assert r7["data"]["recipient_name"] == "Suk Lol"
    assert r7["data"]["total_amount"] == 28000.0

    r8 = _post_wa(client, phone, "oui", secret)[0]
    assert r8["intent"] == "order_created"
    assert r8["data"]["total_amount"] == 28000.0
    assert r8["data"]["delivery_pin"] is not None


def test_rule_based_multi_product_cart_correction_and_side_question(client, monkeypatch):
    """Vérifie le multi-produits, la correction de panier et les digressions en mode moteur métier."""
    secret = "wa-hybrid-secret-5"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Pat Rule", "slug": "pat-rule"}
    ).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Citron", "slug": "tarte-rule", "base_price": "8000.00"},
    )
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Gâteau Chocolat", "slug": "gateau-rule", "base_price": "12000.00"},
    )

    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={"whatsapp_llm_enabled": False, "whatsapp_rule_assistant_enabled": True},
    )

    phone = "22997112233"
    # 1. Commande directe multi-produits sans verbe 'commander'
    r1 = _post_wa(client, phone, "Deux TARTE CITRON 1 gateau chocolat", secret)[0]
    assert r1["intent"] == "order_collecting_delivery"
    assert r1["data"]["subtotal"] == 28000.0
    assert len(r1["data"]["items"]) == 2

    # 2. Correction du panier en cours d'étape collecting_delivery
    r2 = _post_wa(client, phone, "J'ai dit trois Tartes Citron et 1 gâteau", secret)[0]
    assert r2["intent"] == "order_collecting_delivery"
    assert r2["data"]["subtotal"] == 36000.0

    # 3. Choix retrait -> collecte du nom -> nettoyage de 'Mon nom est ...'
    r3 = _post_wa(client, phone, "retrait", secret)[0]
    assert r3["intent"] == "order_collecting_customer_name"

    r4 = _post_wa(client, phone, "Mon nom est Suk Lol", secret)[0]
    assert r4["intent"] == "order_collecting_phone"

    # 4. Question annexe 'Je veux promo' pendant la collecte du numéro -> ne bloque pas sur Numéro invalide
    r5 = _post_wa(client, phone, "Je veux promo", secret)[0]
    assert r5["intent"] == "promotions"
    assert "Pour poursuivre votre commande" in r5["answer"]

    # 5. Reprise naturelle avec 'même' puis confirmation
    r6 = _post_wa(client, phone, "même", secret)[0]
    assert r6["intent"] == "order_awaiting_confirmation"
    assert r6["data"]["recipient_name"] == "Suk Lol"
    assert r6["data"]["total_amount"] == 36000.0


