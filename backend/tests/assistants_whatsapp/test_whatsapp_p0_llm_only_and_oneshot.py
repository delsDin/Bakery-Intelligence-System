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
