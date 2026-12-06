"""Tests : transcription audio Groq Whisper et lecture multimodale d'images.

Couvre :
- Transcription audio réussie injectée dans le parcours de commande.
- Échec de transcription audio -> message client explicite + escalade humaine automatique.
- Lecture d'image (avec et sans légende) routée uniquement vers les fournisseurs compatibles vision
  (en ignorant custom si CUSTOM_LLM_SUPPORTS_VISION=False).
- Escalade humaine automatique lorsqu'aucun fournisseur vision n'est disponible.
"""

import hashlib
import hmac
import json
import secrets

from app.core.config import settings
from app.modules.assistants_whatsapp import llm_orchestrator, media_service


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _post_wa_msg(client, phone: str, msg_obj: dict, secret: str) -> list[dict]:
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "contacts": [{"wa_id": phone, "profile": {"name": "Client Media"}}],
                            "messages": [
                                {
                                    "from": phone,
                                    "id": f"wamid.{secrets.token_hex(6)}",
                                    **msg_obj,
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


def test_whatsapp_audio_transcription_success_and_failure_escalation(client, monkeypatch):
    """Vérifie la transcription audio Groq Whisper réussie et l'escalade humaine en cas d'échec."""
    secret = "wa-lot5-secret-1"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.0)

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={"whatsapp_llm_enabled": False, "whatsapp_rule_assistant_enabled": True},
    )
    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Pat Audio", "slug": "pat-audio"}
    ).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Citron", "slug": "tarte-audio", "base_price": "8000.00"},
    )

    # 1. Succès téléchargement + transcription -> crée la commande normalement
    monkeypatch.setattr(
        media_service,
        "download_whatsapp_media",
        lambda media_id, *, expected_kind, timeout_seconds=15.0: (True, b"OggS-fake-audio", "audio/ogg", None),
    )
    monkeypatch.setattr(
        media_service,
        "transcribe_audio_groq",
        lambda audio_bytes, *, mime_type="audio/ogg", timeout_seconds=20.0: (
            True,
            "Je veux commander 2 Tarte Citron",
            None,
        ),
    )

    r_ok = _post_wa_msg(client, "22997510001", {"type": "audio", "audio": {"id": "media-audio-1"}}, secret)
    assert len(r_ok) == 1
    assert r_ok[0]["intent"] == "order_collecting_delivery"
    assert r_ok[0]["data"]["subtotal"] == 16000.0

    # 2. Échec transcription -> message explicite + escalade humaine + silence du bot ensuite
    monkeypatch.setattr(
        media_service,
        "transcribe_audio_groq",
        lambda audio_bytes, *, mime_type="audio/ogg", timeout_seconds=20.0: (False, None, "Groq Whisper HTTP 503"),
    )

    phone_fail = "22997510002"
    r_fail = _post_wa_msg(client, phone_fail, {"type": "audio", "audio": {"id": "media-audio-2"}}, secret)
    assert len(r_fail) == 1
    assert r_fail[0]["intent"] == "audio_transcription_failed"
    assert "transcrire" in r_fail[0]["answer"].lower()
    assert r_fail[0]["data"]["escalated"] is True

    # 1er message après l'escalade audio -> un seul message doux, puis silence complet si le client persiste
    r_wait = _post_wa_msg(client, phone_fail, {"type": "text", "text": {"body": "Bonjour"}}, secret)
    assert len(r_wait) == 1
    assert r_wait[0]["intent"] == "human_handoff_waiting"

    r_silent = _post_wa_msg(client, phone_fail, {"type": "text", "text": {"body": "Allo ?"}}, secret)
    assert r_silent == []


def test_whatsapp_image_vision_routing_and_fallback_escalation(client, monkeypatch):
    """Vérifie la lecture d'images (avec/sans texte) avec filtrage vision et escalade si indisponible."""
    llm_orchestrator.llm_circuit_breaker.reset()
    secret = "wa-lot5-secret-2"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "CUSTOM_LLM_API_KEY", "fake-custom")
    monkeypatch.setattr(settings, "CUSTOM_LLM_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "CUSTOM_LLM_API_BASE_URL", "https://api.groq.com/openai/v1")
    monkeypatch.setattr(settings, "CUSTOM_LLM_SUPPORTS_VISION", False)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini")

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={
            "whatsapp_llm_enabled": True,
            "whatsapp_rule_assistant_enabled": False,
            "whatsapp_llm_primary_provider": "custom",
            "whatsapp_llm_fallback_order": "custom,gemini",
        },
    )

    monkeypatch.setattr(
        media_service,
        "download_whatsapp_media",
        lambda media_id, *, expected_kind, timeout_seconds=15.0: (True, b"\xff\xd8\xff-fake-jpg", "image/jpeg", None),
    )

    called_providers: list[str] = []
    received_images: list[tuple[bytes, str] | None] = []

    def _mock_vision_llm(
        provider: str,
        *,
        system_prompt: str,
        user_message: str,
        timeout_seconds: float = 8.0,
        history: list[dict[str, str]] | None = None,
        image_data: tuple[bytes, str] | None = None,
    ):
        called_providers.append(provider)
        received_images.append(image_data)
        return True, {
            "action": "chat",
            "reply": "Très joli gâteau d'anniversaire au chocolat ! Nous pouvons réaliser un modèle similaire sur commande.",
        }, None

    monkeypatch.setattr(llm_orchestrator, "call_llm_provider", _mock_vision_llm)

    # 1. Image avec légende : custom (sans vision) est ignoré, gemini (vision) est appelé directement
    r_img = _post_wa_msg(
        client,
        "22997510003",
        {"type": "image", "image": {"id": "media-img-1", "caption": "Pouvez-vous faire ce gâteau ?"}},
        secret,
    )
    assert len(r_img) == 1
    assert called_providers == ["gemini"]
    assert received_images[0] == (b"\xff\xd8\xff-fake-jpg", "image/jpeg")
    assert r_img[0]["data"]["input_media"] == "image"
    assert "chocolat" in r_img[0]["answer"].lower()

    # 2. Image sans texte : fonctionne aussi
    r_img_no_txt = _post_wa_msg(
        client,
        "22997510003",
        {"type": "image", "image": {"id": "media-img-2"}},
        secret,
    )
    assert len(r_img_no_txt) == 1
    assert called_providers == ["gemini", "gemini"]

    # 3. Aucun fournisseur compatible vision configuré -> escalade humaine automatique
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    r_esc = _post_wa_msg(
        client,
        "22997510004",
        {"type": "image", "image": {"id": "media-img-3", "caption": "Voici ma capture"}},
        secret,
    )
    assert len(r_esc) == 1
    assert r_esc[0]["intent"] == "image_escalated_to_human"
    assert r_esc[0]["data"]["escalated"] is True

