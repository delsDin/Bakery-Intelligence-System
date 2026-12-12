"""Tests de validation P0 : architecture 100 % LLM, extraction multi-champs et correctifs critiques."""

import hashlib
import hmac
import json

from app.core.config import settings
from app.modules.assistants_whatsapp import (
    customer_memory_service,
    knowledge_service,
    llm_orchestrator,
)


def _sign_body(raw_body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _send_wa_msg(client, phone: str, msg_obj: dict, secret: str) -> list[dict]:
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "contacts": [{"wa_id": phone, "profile": {"name": "Client P0"}}],
                            "messages": [{"from": phone, **msg_obj}],
                        }
                    }
                ]
            }
        ]
    }
    raw = json.dumps(payload).encode("utf-8")
    resp = client.post(
        "/api/webhooks/whatsapp",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign_body(raw, secret)},
    )
    assert resp.status_code == 200
    return resp.json()["replies"]


def test_rule_assistant_completely_removed(client, monkeypatch):
    """Vérifie que l'assistant métier à règles est totalement désactivé au profit du 100 % LLM."""
    llm_orchestrator.llm_circuit_breaker.reset()
    secret = "wa-p0-llm-only"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.0)

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={"whatsapp_llm_enabled": False, "whatsapp_rule_assistant_enabled": True},
    )

    status_resp = client.get("/api/assistant/engine-status", headers=admin_headers)
    assert status_resp.status_code == 200
    st = status_resp.json()
    assert st["active_mode"] == "disabled"
    assert st["whatsapp_rule_assistant_enabled"] is False

    # Aucune réponse automatique via moteur à règles lorsque le LLM est désactivé
    replies = _send_wa_msg(client, "22997001122", {"type": "text", "text": {"body": "Bonjour"}}, secret)
    assert replies == []


def test_oneshot_multi_field_order_extraction(client, monkeypatch):
    """Vérifie qu'un message riche remplit tous les champs en une passe et ne demande que ce qui manque."""
    llm_orchestrator.llm_circuit_breaker.reset()
    secret = "wa-p0-oneshot"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.0)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={
            "whatsapp_llm_enabled": True,
            "whatsapp_llm_primary_provider": "gemini",
            "whatsapp_llm_fallback_order": "gemini",
        },
    )
    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Pat P0", "slug": "pat-p0"}
    ).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Citron", "slug": "tarte-citron-p0", "base_price": "8000.00"},
    )
    client.post(
        "/api/deliveries/zones",
        headers=admin_headers,
        json={"name": "Calavi", "fee": "1500.00", "is_active": True},
    )

    def _mock_llm(provider, *, system_prompt, user_message, timeout_seconds=8.0, history=None):
        return (
            True,
            {
                "action": "upsert_order",
                "items": [{"product_name": "Tarte Citron", "quantity": 2}],
                "reception_mode": "livraison",
                "requested_date": "demain 10h",
                "address": "Calavi Zogbadjè derrière le SBEE",
                "phone": "+22997000001",
            },
            None,
        )

    monkeypatch.setattr(llm_orchestrator, "call_llm_provider", _mock_llm)

    msg = "Je veux 2 Tarte Citron pour demain 10h. Je suis à Calavi Zogbadjè derrière le SBEE. Mon numéro est +22997000001"
    replies = _send_wa_msg(client, "22997000001", {"type": "text", "text": {"body": msg}}, secret)
    assert len(replies) == 1
    rep = replies[0]
    # Tous les champs sauf le nom complet ont été remplis d'un seul coup !
    assert rep["intent"] == "order_collecting_customer_name"
    assert "nom" in rep["answer"].lower()


def test_p0_bugfixes_kb_empty_reactions_and_allergies(client, monkeypatch):
    """Vérifie search_knowledge sans résultat, silence sur reaction/sticker et conservation intégrale des allergies."""
    assert knowledge_service.search_knowledge("sujet totalement inexistant zzz999") == []

    secret = "wa-p0-reactions"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.0)

    assert _send_wa_msg(client, "22997009988", {"type": "reaction", "reaction": {"emoji": "👍"}}, secret) == []
    assert _send_wa_msg(client, "22997009988", {"type": "sticker", "sticker": {"id": "stk-1"}}, secret) == []

    # Vérifier qu'aucune allergie n'est tronquée au-delà de 8 entrées
    from app.core.database import get_db
    from app.models import Customer

    db_gen = client.app.dependency_overrides[get_db]()
    db_session = next(db_gen)
    try:
        cust = Customer(first_name="Test", last_name="Allergie", phone="+22997008877")
        db_session.add(cust)
        db_session.commit()
        db_session.refresh(cust)
        for idx in range(10):
            customer_memory_service.remember_customer_preference(
                db_session, customer=cust, category="allergy", value=f"Allergene{idx}"
            )
        summary = customer_memory_service.build_customer_memory_summary(db_session, cust)
        for idx in range(10):
            assert f"Allergene{idx}" in summary
    finally:
        db_gen.close()


def test_p1_interactive_buttons_read_receipt_and_formatting(client, monkeypatch):
    """Vérifie la génération de boutons interactifs Meta, la réception d'un clic bouton et le marquage read tardif."""
    from app.modules.assistants_whatsapp import whatsapp_service
    from tests.assistants_whatsapp._llm_test_helpers import enable_mocked_llm_passthrough

    # 1. Formatage gras WhatsApp et payload interactive (max 3 boutons <= 20 chars)
    assert whatsapp_service._format_whatsapp_text("Bonjour **client**") == "Bonjour *client*"
    payload = whatsapp_service.build_whatsapp_interactive_buttons_payload(
        "+22997000001",
        "Souhaitez-vous **livraison** ou **retrait** ?",
        ["Retrait à l'atelier", "Livraison", "Annuler"],
    )
    assert payload is not None
    assert payload["type"] == "interactive"
    assert payload["interactive"]["type"] == "button"
    assert len(payload["interactive"]["action"]["buttons"]) == 3
    assert payload["interactive"]["body"]["text"] == "Souhaitez-vous *livraison* ou *retrait* ?"

    # 2. Envoi live : status='read' envoyé juste avant le message sortant
    monkeypatch.setattr(settings, "WHATSAPP_ENABLED", True)
    monkeypatch.setattr(settings, "WHATSAPP_ACCESS_TOKEN", "fake-token")
    monkeypatch.setattr(settings, "WHATSAPP_PHONE_NUMBER_ID", "123456")
    sent_payloads: list[dict] = []

    def _fake_post_json(url, *, payload, headers=None, timeout_seconds=10.0, max_retries=2):
        sent_payloads.append(payload)
        return True, 200, {"messages": [{"id": "wamid.out.1"}]}, None

    monkeypatch.setattr(whatsapp_service, "post_json", _fake_post_json)
    ok, wamid, err = whatsapp_service.dispatch_whatsapp_http(
        "+22997000001",
        "Choisissez votre mode :",
        buttons=["Retrait", "Livraison"],
        mark_read_wamid="in:wamid.client.42",
    )
    assert ok is True
    assert wamid == "wamid.out.1"
    assert err is None
    assert len(sent_payloads) == 2
    assert sent_payloads[0] == {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": "wamid.client.42",
    }
    assert sent_payloads[1]["type"] == "interactive"

    # 3. Réception webhook d'un clic sur bouton interactif Meta (type='interactive')
    monkeypatch.setattr(settings, "WHATSAPP_ENABLED", False)
    secret = "wa-p1-interactive"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.0)
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    enable_mocked_llm_passthrough(client, admin_headers, monkeypatch)

    replies = _send_wa_msg(
        client,
        "22997007766",
        {
            "type": "interactive",
            "interactive": {"type": "button_reply", "button_reply": {"id": "btn_1", "title": "Quels sont vos horaires ?"}},
        },
        secret,
    )
    assert len(replies) == 1
    assert replies[0]["intent"] == "delivery_and_info"


def test_p3_dashboard_inbox_files_and_staff_hardening(client, monkeypatch):
    """Vérifie la boîte de réception humaine dashboard, le CRUD fichiers Markdown et les garde-fous staff."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # 1. Création d'un client
    reg = client.post(
        "/api/customers",
        headers=admin_headers,
        json={"first_name": "Koffi", "last_name": "Mensah", "phone": "+22997005544"},
    )
    assert reg.status_code == 201
    cust_id = reg.json()["id"]

    # 2. Pause manuelle + réponse directe depuis le dashboard -> historisée dans /conversations
    p_resp = client.post(
        f"/api/assistant/handoffs/{cust_id}/pause",
        headers=admin_headers,
        json={"reason": "suivi_devis_vip"},
    )
    assert p_resp.status_code == 200
    assert p_resp.json()["escalated"] is True

    r_resp = client.post(
        f"/api/assistant/handoffs/{cust_id}/reply",
        headers=admin_headers,
        json={"message": "Bonjour Koffi, votre devis est de 25000 FCFA."},
    )
    assert r_resp.status_code == 200
    assert r_resp.json()["status"] == "sent"

    threads = client.get("/api/assistant/conversations", headers=admin_headers).json()
    match = next((t for t in threads if t["customer_id"] == cust_id), None)
    assert match is not None
    assert match["handoff_active"] is True
    assert "25000 FCFA" in match["last_message"]

    # 3. Commande staff web '/staff escalades' et date invalide sans crash 500
    esc_web = client.post("/api/assistant/staff", headers=admin_headers, json={"question": "escalades"})
    assert esc_web.status_code == 200
    assert esc_web.json()["intent"] == "handoffs_list"
    assert "Koffi Mensah" in esc_web.json()["answer"]

    bad_date = client.post(
        "/api/assistant/staff",
        headers=admin_headers,
        json={"question": "planning du jour 2026-02-31"},
    )
    assert bad_date.status_code == 200
    assert bad_date.json()["intent"] == "invalid_date"

    # 4. Liste des fichiers Markdown prompts/knowledge et refus path traversal
    files_resp = client.get("/api/assistant/files", headers=admin_headers)
    assert files_resp.status_code == 200
    filenames = {(f["kind"], f["filename"]) for f in files_resp.json()}
    assert ("prompts", "regles_assistant.md") in filenames
    assert ("prompts", "glossaire_whisper.md") in filenames

    bad_file = client.put(
        "/api/assistant/files/prompts/..evil.md",
        headers=admin_headers,
        json={"content": "hack"},
    )
    assert bad_file.status_code == 400


def test_production_stabilization_buttons_dedup_fallback_and_rbac(client, monkeypatch):
    """Vérifie déduplication boutons, repli texte sur HTTP 400, fallback escalade admin et RBAC conversations."""
    from app.modules.assistants_whatsapp import whatsapp_service

    # 1. Déduplication des boutons interactifs (ex. ["Annuler", "Annuler"] -> 1 seul bouton)
    payload = whatsapp_service.build_whatsapp_interactive_buttons_payload(
        "+22997000001", "Votre adresse ?", ["Annuler", "Annuler", "annuler"]
    )
    assert payload is not None
    assert len(payload["interactive"]["action"]["buttons"]) == 1

    # 2. Repli automatique sur message texte si Meta renvoie HTTP 400 sur payload interactif
    monkeypatch.setattr(settings, "WHATSAPP_ENABLED", True)
    monkeypatch.setattr(settings, "WHATSAPP_ACCESS_TOKEN", "fake-token")
    monkeypatch.setattr(settings, "WHATSAPP_PHONE_NUMBER_ID", "123456")
    calls: list[dict] = []

    def _fake_post(url, *, payload, headers=None, timeout_seconds=10.0, max_retries=2):
        calls.append(payload)
        if payload.get("type") == "interactive":
            return False, 400, {"error": {"code": 100, "message": "Invalid button"}}, "HTTP 400"
        return True, 200, {"messages": [{"id": "wamid.fallback.1"}]}, None

    monkeypatch.setattr(whatsapp_service, "post_json", _fake_post)
    ok, wamid, err = whatsapp_service.dispatch_whatsapp_http(
        "+22997000001", "Choisissez :", buttons=["Oui", "Non"]
    )
    assert ok is True
    assert wamid == "wamid.fallback.1"
    assert err is None
    assert [c["type"] for c in calls] == ["interactive", "text"]

    # 3. RBAC strict : un compte production ne peut pas lire /api/assistant/conversations
    monkeypatch.setattr(settings, "WHATSAPP_ENABLED", False)
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_user = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Patissier Test",
            "email": "patissier.rbac@bakery-atelier.com",
            "phone": "+22997654321",
            "password": "Password123!",
            "role_codes": ["production"],
        },
    )
    assert prod_user.status_code == 201
    prod_headers = _login_staff(client, "patissier.rbac@bakery-atelier.com", "Password123!")
    assert client.get("/api/assistant/conversations", headers=prod_headers).status_code == 403
    assert client.get("/api/assistant/handoffs", headers=prod_headers).status_code == 403



