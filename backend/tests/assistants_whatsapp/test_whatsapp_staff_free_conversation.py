"""Tests : conversation libre du personnel sans /atelier.

Couvre :
- Le routage automatique par numéro WhatsApp vers l'assistant personnel sans préfixe /atelier.
- La conversation libre LLM filtrée par rôle RBAC avec mémoire dédiée.
- L'autorisation manuelle obligatoire pour toute modification (proposition puis 'confirmer <id>' / 'annuler <id>').
- Le repli transparent sur le moteur métier personnel lorsque le LLM est désactivé.
- L'isolation stricte du grade livreur sans préfixe /atelier.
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
                            "contacts": [{"wa_id": phone, "profile": {"name": "Staff Libre"}}],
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


def test_staff_free_conversation_llm_rbac_and_manual_confirmation_without_prefix(client, monkeypatch):
    """Vérifie la discussion libre LLM du personnel sans /atelier avec RBAC et validation manuelle."""
    llm_orchestrator.llm_circuit_breaker.reset()
    secret = "wa-lot3b-secret-1"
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

    # Création d'un compte production et d'un ingrédient Farine
    client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Chef Production",
            "email": "prod.libre@bakery-atelier.com",
            "phone": "+22997810001",
            "password": "Password123!",
            "role_codes": ["production"],
        },
    )
    ing_resp = client.post(
        "/api/recipes/ingredients",
        headers=admin_headers,
        json={"name": "Farine", "unit": "kg", "current_stock": "10.0", "min_stock_alert": "3.0"},
    )
    assert ing_resp.status_code == 201
    ing_id = ing_resp.json()["id"]

    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Pat 3b", "slug": "pat-3b"}
    ).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Citron", "slug": "tarte-3b", "base_price": "8000.00"},
    )

    captured_prompts: list[str] = []
    captured_histories: list[list[dict]] = []

    def _mock_staff_llm(
        provider: str,
        *,
        system_prompt: str,
        user_message: str,
        timeout_seconds: float = 8.0,
        history: list[dict[str, str]] | None = None,
    ):
        captured_prompts.append(system_prompt)
        captured_histories.append(list(history or []))
        low = user_message.lower()
        if "bonjour" in low:
            return True, {"action": "chat", "reply": "Bonjour Chef Production, comment puis-je vous aider aujourd'hui ?"}, None
        if "farine" in low:
            return True, {"action": "propose_action", "command_text": "Ajoute 5 kg de Farine en stock"}, None
        if "prix" in low:
            return True, {"action": "propose_action", "command_text": "Change le prix de Tarte Citron à 9000"}, None
        return True, {"action": "staff_query", "command_text": user_message}, None

    monkeypatch.setattr(llm_orchestrator, "call_llm_provider", _mock_staff_llm)

    prod_phone = "22997810001"
    # 1. Discussion naturelle sans /atelier
    r1 = _send_wa(client, prod_phone, "Bonjour", secret)
    assert r1["intent"] == "staff_llm_chat"
    assert "Chef Production" in captured_prompts[-1]
    assert "AUTORISATION MANUELLE OBLIGATOIRE" in captured_prompts[-1]
    assert "modifier prix produit" not in captured_prompts[-1]

    # 2. Demande de modification stock sans /atelier -> crée une proposition en attente (stock non modifié)
    r2 = _send_wa(client, prod_phone, "Ajoute 5 kg de Farine en stock s'il te plaît", secret)
    assert r2["intent"] == "action_proposed"
    assert len(captured_histories[-1]) == 2
    action_id = r2["data"]["action_id"]

    # Stock encore à 10.0 avant autorisation manuelle
    ing_before = next(
        i for i in client.get("/api/recipes/ingredients", headers=admin_headers).json() if i["id"] == ing_id
    )
    assert float(ing_before["current_stock"]) == 10.0

    # 3. Confirmation manuelle directe sans /atelier -> stock passe à 15.0
    r3 = _send_wa(client, prod_phone, f"confirmer {action_id}", secret)
    assert r3["intent"] == "action_confirmed"
    ing_after = next(
        i for i in client.get("/api/recipes/ingredients", headers=admin_headers).json() if i["id"] == ing_id
    )
    assert float(ing_after["current_stock"]) == 15.0

    # 4. Tentative hors rôle (modifier prix réservé admin) -> refusée par RBAC
    r4 = _send_wa(client, prod_phone, "Change le prix de Tarte Citron à 9000", secret)
    assert r4["intent"] == "forbidden"


def test_staff_free_conversation_rule_fallback_and_courier_isolation(client, monkeypatch):
    """Vérifie le repli métier personnel sans /atelier, l'annulation et l'isolation livreur."""
    secret = "wa-lot3b-secret-2"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={"whatsapp_llm_enabled": False, "whatsapp_rule_assistant_enabled": False},
    )

    client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Admin Libre",
            "email": "admin.libre@bakery-atelier.com",
            "phone": "+22997810002",
            "password": "Password123!",
            "role_codes": ["admin"],
        },
    )
    client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Livreur Libre",
            "email": "livreur.libre@bakery-atelier.com",
            "phone": "+22997810003",
            "password": "Password123!",
            "role_codes": ["livreur"],
        },
    )
    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Pat 3b2", "slug": "pat-3b2"}
    ).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Citron", "slug": "tarte-3b2", "base_price": "8000.00"},
    ).json()["id"]

    # Admin consulte les alertes stock sans /atelier (même si LLM et métier client sont OFF)
    r_stock = _send_wa(client, "22997810002", "alertes stock", secret)
    assert r_stock["intent"] == "stock_alerts"
    assert r_stock["data"]["engine_used"] == "rule_based_staff"

    # Admin propose changement de prix sans /atelier puis annule manuellement
    r_prop = _send_wa(client, "22997810002", "Change le prix de Tarte Citron à 9500", secret)
    assert r_prop["intent"] == "action_proposed"
    act_id = r_prop["data"]["action_id"]

    r_cancel = _send_wa(client, "22997810002", f"annuler {act_id}", secret)
    assert r_cancel["intent"] == "action_cancelled"
    prod_after = client.get(f"/api/products/{prod_id}").json()
    assert float(prod_after["base_price"]) == 8000.0

    # Livreur sans /atelier : accès refusé aux alertes stock
    r_liv_forb = _send_wa(client, "22997810003", "alertes stock", secret)
    assert r_liv_forb["intent"] == "staff_unauthorized"

