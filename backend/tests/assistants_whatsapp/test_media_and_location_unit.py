"""Tests unitaires couvrant media_service.py et location_service.py avec simulation httpx."""

from typing import Any

import httpx

from app.core.config import settings
from app.modules.assistants_whatsapp import location_service, media_service


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        *,
        json_data: Any = None,
        content: bytes = b"",
        headers: dict[str, str] | None = None,
    ):
        self.status_code = status_code
        self._json = json_data
        self.content = content
        self.headers = headers or {}

    def json(self) -> Any:
        return self._json


class _FakeClient:
    def __init__(self, responses: list[_FakeResponse]):
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("GET", url))
        return self._responses.pop(0)

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("POST", url))
        return self._responses.pop(0)


def test_media_service_download_and_whisper_transcription(monkeypatch):
    """Couvre load_whisper_prompt, download_whatsapp_media et transcribe_audio_groq."""
    prompt_txt = media_service.load_whisper_prompt()
    assert "Cotonou" in prompt_txt
    # 2e appel servi depuis le cache mtime
    assert media_service.load_whisper_prompt() == prompt_txt

    # Garde-fous d'entrée
    ok, data, mime, err = media_service.download_whatsapp_media("", expected_kind="audio")
    assert ok is False and err == "media_id manquant"

    monkeypatch.setattr(settings, "WHATSAPP_ACCESS_TOKEN", "")
    ok, data, mime, err = media_service.download_whatsapp_media("m1", expected_kind="audio")
    assert ok is False and "WHATSAPP_ACCESS_TOKEN" in (err or "")

    monkeypatch.setattr(settings, "WHATSAPP_ACCESS_TOKEN", "fake-wa-token")
    monkeypatch.setattr(settings, "WHATSAPP_MAX_MEDIA_SIZE_MB", 1)

    # Succès téléchargement audio
    fake_ok = _FakeClient(
        [
            _FakeResponse(200, json_data={"url": "https://lookaside.fbsbx.com/m1", "mime_type": "audio/ogg; codecs=opus", "file_size": 12}),
            _FakeResponse(200, content=b"OggS-audio-1"),
        ]
    )
    monkeypatch.setattr(httpx, "Client", lambda **kw: fake_ok)
    ok, data, mime, err = media_service.download_whatsapp_media("m1", expected_kind="audio")
    assert ok is True and data == b"OggS-audio-1" and mime == "audio/ogg" and err is None

    # MIME non autorisé
    fake_mime = _FakeClient(
        [_FakeResponse(200, json_data={"url": "https://lookaside.fbsbx.com/m2", "mime_type": "application/pdf", "file_size": 10})]
    )
    monkeypatch.setattr(httpx, "Client", lambda **kw: fake_mime)
    ok, _, _, err = media_service.download_whatsapp_media("m2", expected_kind="image")
    assert ok is False and "non autorisé" in (err or "")

    # Fichier trop volumineux (métadonnée)
    fake_big = _FakeClient(
        [_FakeResponse(200, json_data={"url": "https://lookaside.fbsbx.com/m3", "mime_type": "image/png", "file_size": 5 * 1024 * 1024})]
    )
    monkeypatch.setattr(httpx, "Client", lambda **kw: fake_big)
    ok, _, _, err = media_service.download_whatsapp_media("m3", expected_kind="image")
    assert ok is False and "volumineux" in (err or "")

    # Erreur HTTP lookup
    monkeypatch.setattr(httpx, "Client", lambda **kw: _FakeClient([_FakeResponse(404)]))
    ok, _, _, err = media_service.download_whatsapp_media("m4", expected_kind="audio")
    assert ok is False and "HTTP 404" in (err or "")

    # Transcription Groq Whisper : sans clé, vide, succès, HTTP 503
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")
    ok_t, _, err_t = media_service.transcribe_audio_groq(b"abc")
    assert ok_t is False and "GROQ_API_KEY" in (err_t or "")

    monkeypatch.setattr(settings, "GROQ_API_KEY", "fake-groq-key")
    ok_t, _, err_t = media_service.transcribe_audio_groq(b"")
    assert ok_t is False and err_t == "Audio vide"

    fake_tr_ok = _FakeClient([_FakeResponse(200, json_data={"text": "Bonjour, 2 tartes citron pour Zogbadjè"})])
    monkeypatch.setattr(httpx, "Client", lambda **kw: fake_tr_ok)
    ok_t, txt, err_t = media_service.transcribe_audio_groq(b"OggS-data", mime_type="audio/ogg")
    assert ok_t is True and "Zogbadjè" in (txt or "") and err_t is None

    monkeypatch.setattr(httpx, "Client", lambda **kw: _FakeClient([_FakeResponse(503)]))
    ok_t, _, err_t = media_service.transcribe_audio_groq(b"OggS-data")
    assert ok_t is False and "HTTP 503" in (err_t or "")


def test_location_service_redirects_nominatim_cache_and_ssrf(monkeypatch):
    """Couvre is_allowed_map_url, _follow_map_redirects (consent.google.com), Nominatim + cache et resolve_map_link."""
    location_service._NOMINATIM_CACHE.clear()
    monkeypatch.setattr(location_service, "_LAST_NOMINATIM_TS", 0.0)
    monkeypatch.setattr(location_service.time, "sleep", lambda _s: None)

    # Validation liste blanche anti-SSRF
    assert location_service.is_allowed_map_url("https://maps.app.goo.gl/abc") is True
    assert location_service.is_allowed_map_url("https://maps.google.bj/?q=6.36,2.40") is True
    assert location_service.is_allowed_map_url("https://www.google.com/search?q=hack") is False
    assert location_service.is_allowed_map_url("http://127.0.0.1/admin") is False
    assert location_service.resolve_map_link("Bonjour sans lien") is None

    # Redirection maps.app.goo.gl -> consent.google.com -> /maps/search/6.363138,+2.407909 + géocodage Nominatim
    fake_seq = _FakeClient(
        [
            _FakeResponse(
                302,
                headers={
                    "location": "https://consent.google.com/m?continue=https%3A%2F%2Fwww.google.com%2Fmaps%2Fsearch%2F6.363138%2C%2B2.407909"
                },
            ),
            _FakeResponse(200),
            _FakeResponse(
                200,
                json_data={
                    "address": {
                        "road": "Rue 402",
                        "suburb": "Gbegamey",
                        "city": "Cotonou",
                    }
                },
            ),
        ]
    )
    monkeypatch.setattr(httpx, "Client", lambda **kw: fake_seq)

    res = location_service.resolve_map_link("Livrez ici svp : https://maps.app.goo.gl/wTqv1nsX28rtvVxG9")
    assert res is not None
    assert res["resolved"] is True
    assert res["latitude"] == 6.363138
    assert res["longitude"] == 2.407909
    assert res["address"] == "Rue 402, Gbegamey, Cotonou"

    # 2e appel Nominatim sur les mêmes coordonnées -> servi depuis le cache sans appel HTTP
    called_again = False

    def _fail_client(**kw):
        nonlocal called_again
        called_again = True
        raise AssertionError("Ne doit pas appeler Nominatim si présent en cache")

    monkeypatch.setattr(httpx, "Client", _fail_client)
    assert location_service.reverse_geocode_nominatim(6.363138, 2.407909) == "Rue 402, Gbegamey, Cotonou"
    assert called_again is False

    # Lien non résolvable -> resolved=False
    monkeypatch.setattr(httpx, "Client", lambda **kw: _FakeClient([_FakeResponse(200)]))
    unresolved = location_service.resolve_map_link("https://maps.app.goo.gl/inconnu")
    assert unresolved is not None and unresolved["resolved"] is False
