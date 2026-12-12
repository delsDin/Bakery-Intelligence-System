"""Utilitaires de simulation LLM pour les tests WhatsApp 100 % LLM."""

from app.core.config import settings
from app.modules.assistants_whatsapp import llm_orchestrator


def enable_mocked_llm_passthrough(client, admin_headers, monkeypatch) -> None:
    """Active le mode 100 % LLM avec un fournisseur Gemini simulé pour les tests de flux."""
    llm_orchestrator.llm_circuit_breaker.reset()
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={
            "whatsapp_llm_enabled": True,
            "whatsapp_llm_primary_provider": "gemini",
            "whatsapp_llm_fallback_order": "gemini",
        },
    )
    monkeypatch.setattr(
        llm_orchestrator,
        "call_llm_provider",
        lambda provider, *, system_prompt, user_message, timeout_seconds=8.0, history=None: (
            True,
            {"normalized_command": user_message, "direct_reply": None},
            None,
        ),
    )

