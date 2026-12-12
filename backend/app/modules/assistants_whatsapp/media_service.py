"""Service multimédia WhatsApp : téléchargement sécurisé Meta Graph et transcription Groq Whisper.

Gère :
- Le téléchargement borné en taille et en type MIME des fichiers audio et images
  transmis par un client via Meta WhatsApp Cloud API.
- La transcription des messages vocaux (ogg/opus, mp3, mp4, wav, webm) via
  l'API Groq Whisper (endpoint compatible OpenAI /audio/transcriptions).
"""

from pathlib import Path

import httpx

from app.core.config import settings

WHISPER_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "glossaire_whisper.md"
_whisper_prompt_cache: tuple[float, str] | None = None
_DEFAULT_WHISPER_PROMPT = (
    "Pâtisserie, gâteau, tarte citron, croissant, fraisier, sur mesure, "
    "Cotonou, Abomey-Calavi, Zogbadjè, Menontin, Cadjehoun, Akpakpa, "
    "Fidjrossè, Gbegamey, Ganhi, Godomey, livraison, retrait, Mobile Money."
)


def load_whisper_prompt() -> str:
    """Charge le glossaire vocal depuis prompts/glossaire_whisper.md avec mise en cache par mtime."""
    global _whisper_prompt_cache
    try:
        mtime = WHISPER_PROMPT_PATH.stat().st_mtime
        if _whisper_prompt_cache is not None and _whisper_prompt_cache[0] == mtime:
            return _whisper_prompt_cache[1]
        lines = [
            line.strip()
            for line in WHISPER_PROMPT_PATH.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        prompt = " ".join(lines).strip() or _DEFAULT_WHISPER_PROMPT
        _whisper_prompt_cache = (mtime, prompt)
        return prompt
    except Exception:
        return _DEFAULT_WHISPER_PROMPT

ALLOWED_AUDIO_MIMES: frozenset[str] = frozenset(
    {
        "audio/ogg",
        "audio/opus",
        "audio/mpeg",
        "audio/mp4",
        "audio/aac",
        "audio/wav",
        "audio/webm",
        "audio/amr",
    }
)

ALLOWED_IMAGE_MIMES: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/jpg",
        "image/png",
        "image/webp",
    }
)

MIME_EXTENSION_MAP: dict[str, str] = {
    "audio/ogg": "ogg",
    "audio/opus": "ogg",
    "audio/mpeg": "mp3",
    "audio/mp4": "m4a",
    "audio/aac": "aac",
    "audio/wav": "wav",
    "audio/webm": "webm",
    "audio/amr": "amr",
}


def download_whatsapp_media(
    media_id: str,
    *,
    expected_kind: str,
    timeout_seconds: float = 15.0,
) -> tuple[bool, bytes | None, str | None, str | None]:
    """Télécharge un média WhatsApp depuis Meta Graph API en contrôlant sa taille et son type MIME.

    Retourne (succes, octets, mime_type, erreur).
    """
    if not media_id or not media_id.strip():
        return False, None, None, "media_id manquant"
    if not settings.WHATSAPP_ACCESS_TOKEN.strip():
        return False, None, None, "WHATSAPP_ACCESS_TOKEN non configuré"

    max_bytes = max(1, int(settings.WHATSAPP_MAX_MEDIA_SIZE_MB)) * 1024 * 1024
    allowed_mimes = ALLOWED_AUDIO_MIMES if expected_kind == "audio" else ALLOWED_IMAGE_MIMES
    headers = {"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"}
    meta_url = f"https://graph.facebook.com/{settings.WHATSAPP_API_VERSION}/{media_id.strip()}"

    try:
        with httpx.Client(timeout=timeout_seconds, follow_redirects=True) as client:
            meta_resp = client.get(meta_url, headers=headers)
            if meta_resp.status_code != 200:
                return False, None, None, f"Meta media lookup HTTP {meta_resp.status_code}"
            info = meta_resp.json()
            download_url = str(info.get("url") or "").strip()
            raw_mime = str(info.get("mime_type") or "").split(";", 1)[0].strip().lower()
            file_size = info.get("file_size")

            if not download_url:
                return False, None, None, "URL média Meta absente"
            if raw_mime and raw_mime not in allowed_mimes:
                return False, None, raw_mime, f"Type MIME non autorisé : {raw_mime}"
            if isinstance(file_size, int) and file_size > max_bytes:
                return False, None, raw_mime, "Fichier média trop volumineux"

            bin_resp = client.get(download_url, headers=headers)
            if bin_resp.status_code != 200:
                return False, None, raw_mime, f"Meta media download HTTP {bin_resp.status_code}"
            content = bin_resp.content
            if not content:
                return False, None, raw_mime, "Fichier média vide"
            if len(content) > max_bytes:
                return False, None, raw_mime, "Fichier média trop volumineux"

            resolved_mime = raw_mime or ("audio/ogg" if expected_kind == "audio" else "image/jpeg")
            return True, content, resolved_mime, None
    except Exception as exc:
        return False, None, None, f"Erreur téléchargement média : {type(exc).__name__}"


def transcribe_audio_groq(
    audio_bytes: bytes,
    *,
    mime_type: str = "audio/ogg",
    timeout_seconds: float = 20.0,
) -> tuple[bool, str | None, str | None]:
    """Transcrit un message vocal en texte français via Groq Whisper (endpoint compatible OpenAI).

    Retourne (succes, texte_transcrit, erreur).
    """
    api_key = settings.GROQ_API_KEY.strip()
    if not api_key:
        return False, None, "GROQ_API_KEY non configurée"
    if not audio_bytes:
        return False, None, "Audio vide"

    clean_mime = mime_type.split(";", 1)[0].strip().lower()
    ext = MIME_EXTENSION_MAP.get(clean_mime, "ogg")
    url = f"{settings.GROQ_API_BASE_URL.rstrip('/')}/audio/transcriptions"

    try:
        with httpx.Client(timeout=timeout_seconds) as client:
            resp = client.post(
                url,
                headers={"Authorization": f"Bearer {api_key}"},
                data={
                    "model": settings.TRANSCRIPTION_MODEL.strip() or "whisper-large-v3",
                    "language": "fr",
                    "response_format": "json",
                    "prompt": load_whisper_prompt(),
                },
                files={"file": (f"voice.{ext}", audio_bytes, clean_mime or "audio/ogg")},
            )
            if resp.status_code != 200:
                return False, None, f"Groq Whisper HTTP {resp.status_code}"
            body = resp.json()
            text = str(body.get("text") or "").strip()
            if not text:
                return False, None, "Transcription audio vide"
            return True, text, None
    except Exception as exc:
        return False, None, f"Erreur Groq Whisper : {type(exc).__name__}"

