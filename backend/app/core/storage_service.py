"""Service unifié de stockage d'objets (Cloudflare R2 compatible S3 avec repli local).

Gère l'upload, la lecture, le listage et la suppression de médias (photos produits,
photos modèles sur mesure WhatsApp, fichiers Markdown de l'assistant). Lorsque
R2_ENABLED=False ou incomplet, le stockage bascule automatiquement sur le dossier
local settings.UPLOAD_DIR afin que le développement et les tests fonctionnent sans réseau.
"""

import logging
from pathlib import Path
from typing import Any

from app.core.config import settings

logger = logging.getLogger("bakery_api")


def is_r2_configured() -> bool:
    """Indique si Cloudflare R2 est activé et intégralement configuré."""
    return bool(
        settings.R2_ENABLED
        and settings.R2_ACCOUNT_ID.strip()
        and settings.R2_ACCESS_KEY_ID.strip()
        and settings.R2_SECRET_ACCESS_KEY.strip()
        and settings.R2_BUCKET_NAME.strip()
    )


def _get_r2_client() -> Any:
    """Construit un client boto3 S3 compatible Cloudflare R2 (boto3 >= 1.36)."""
    import boto3
    from botocore.config import Config

    endpoint = f"https://{settings.R2_ACCOUNT_ID.strip()}.r2.cloudflarestorage.com"
    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=settings.R2_ACCESS_KEY_ID.strip(),
        aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY.strip(),
        region_name="auto",
        config=Config(
            signature_version="s3v4",
            connect_timeout=10,
            read_timeout=20,
            retries={"max_attempts": 2, "mode": "standard"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            s3={"addressing_style": "path"},
        ),
    )
    # Cloudflare R2 peut bloquer sur l'en-tête HTTP Expect: 100-continue envoyé par botocore
    def _strip_expect(request: Any, **kwargs: Any) -> None:
        request.headers.pop("Expect", None)

    client.meta.events.register("before-send.s3.*", _strip_expect)
    return client


def _clean_key(key: str) -> str:
    """Normalise une clé d'objet en empêchant toute traversée de répertoire."""
    cleaned = key.strip().lstrip("/")
    parts = [p for p in cleaned.split("/") if p and p not in (".", "..")]
    return "/".join(parts)


def _build_public_url(key: str) -> str:
    """Construit l'URL publique (HTTPS R2 ou MEDIA_URL_PREFIX/... en local)."""
    clean_k = _clean_key(key)
    base = settings.R2_PUBLIC_BASE_URL.strip().rstrip("/")
    if is_r2_configured() and base:
        return f"{base}/{clean_k}"
    prefix = settings.MEDIA_URL_PREFIX.strip().rstrip("/") or "/media"
    return f"{prefix}/{clean_k}"


def extract_key_from_url(url_or_key: str) -> str | None:
    """Extrait la clé d'objet relative depuis une URL publique R2, /media/... ou une clé directe."""
    raw = (url_or_key or "").strip()
    if not raw:
        return None
    base = settings.R2_PUBLIC_BASE_URL.strip().rstrip("/")
    if base and raw.startswith(f"{base}/"):
        return _clean_key(raw[len(base) + 1 :])
    prefix = settings.MEDIA_URL_PREFIX.strip().rstrip("/") or "/media"
    if raw.startswith(f"{prefix}/"):
        return _clean_key(raw[len(prefix) + 1 :])
    if not raw.startswith(("http://", "https://")):
        return _clean_key(raw)
    return None


def upload_bytes(
    data: bytes,
    *,
    key: str,
    content_type: str = "application/octet-stream",
    cache_control: str = "public, max-age=31536000",
) -> str:
    """Stocke des octets dans Cloudflare R2 (si actif) ou sur disque local, puis retourne l'URL publique."""
    clean_k = _clean_key(key)
    if not clean_k:
        raise ValueError("Clé de stockage vide")

    if is_r2_configured():
        client = _get_r2_client()
        client.put_object(
            Bucket=settings.R2_BUCKET_NAME.strip(),
            Key=clean_k,
            Body=data,
            ContentType=content_type,
            CacheControl=cache_control,
        )
        return _build_public_url(clean_k)

    target = Path(settings.MEDIA_DIR).resolve() / clean_k
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    prefix = settings.MEDIA_URL_PREFIX.strip().rstrip("/") or "/media"
    return f"{prefix}/{clean_k}"


def get_bytes(key: str) -> bytes | None:
    """Lit les octets d'un objet depuis Cloudflare R2 ou le disque local."""
    clean_k = _clean_key(key)
    if not clean_k:
        return None

    if is_r2_configured():
        try:
            client = _get_r2_client()
            resp = client.get_object(Bucket=settings.R2_BUCKET_NAME.strip(), Key=clean_k)
            body = resp.get("Body")
            return body.read() if body is not None else None
        except Exception as exc:
            logger.warning("r2_get_object_failed", extra={"key": clean_k, "error": type(exc).__name__})
            return None

    target = Path(settings.MEDIA_DIR).resolve() / clean_k
    if not target.is_file():
        return None
    return target.read_bytes()


def delete_object(url_or_key: str) -> bool:
    """Supprime un objet dans Cloudflare R2 ou sur disque local."""
    clean_k = extract_key_from_url(url_or_key)
    if not clean_k:
        return False

    if is_r2_configured():
        try:
            client = _get_r2_client()
            client.delete_object(Bucket=settings.R2_BUCKET_NAME.strip(), Key=clean_k)
            return True
        except Exception as exc:
            logger.warning("r2_delete_object_failed", extra={"key": clean_k, "error": type(exc).__name__})
            return False

    target = Path(settings.MEDIA_DIR).resolve() / clean_k
    try:
        if target.is_file():
            target.unlink()
            return True
    except OSError:
        return False
    return False


def list_keys(prefix: str = "") -> list[str]:
    """Liste les clés d'objets sous un préfixe donné (R2 ou disque local)."""
    clean_prefix = _clean_key(prefix)
    if is_r2_configured():
        try:
            client = _get_r2_client()
            resp = client.list_objects_v2(
                Bucket=settings.R2_BUCKET_NAME.strip(),
                Prefix=f"{clean_prefix}/" if clean_prefix else "",
            )
            contents = resp.get("Contents") or []
            return [str(item["Key"]) for item in contents if item.get("Key")]
        except Exception as exc:
            logger.warning("r2_list_objects_failed", extra={"prefix": clean_prefix, "error": type(exc).__name__})
            return []

    root = Path(settings.MEDIA_DIR).resolve()
    base_dir = root / clean_prefix if clean_prefix else root
    if not base_dir.is_dir():
        return []
    return [str(p.relative_to(root)).replace("\\", "/") for p in sorted(base_dir.rglob("*")) if p.is_file()]
