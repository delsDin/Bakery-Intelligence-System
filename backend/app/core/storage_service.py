"""Service unifié de stockage d'objets (Cloudflare R2 public + privé avec repli local isolé).

Gère deux espaces strictement isolés :
- Public (`R2_BUCKET_NAME` ou `MEDIA_DIR`) : produits, galerie, promotions.
- Privé (`R2_PRIVATE_BUCKET_NAME` ou `<MEDIA_DIR>_private` hors du montage `/media`) :
  photos modèles sur mesure, preuves de livraison, fichiers Markdown de l'assistant,
  factures et sauvegardes.

En mode R2, toute opération privée échoue explicitement (fail-closed) si
`R2_PRIVATE_BUCKET_NAME` n'est pas configuré, afin d'empêcher toute fuite vers le
bucket public.
"""

import logging
import os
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


def _resolve_bucket(private: bool = False) -> str:
    """Retourne le nom du bucket R2 cible (fail-closed si private=True sans bucket privé configuré)."""
    if private:
        priv_bucket = settings.R2_PRIVATE_BUCKET_NAME.strip()
        if not priv_bucket:
            raise RuntimeError(
                "R2_PRIVATE_BUCKET_NAME doit être configuré pour les opérations privées sur Cloudflare R2."
            )
        return priv_bucket
    return settings.R2_BUCKET_NAME.strip()


def _local_root(private: bool = False) -> Path:
    """Retourne la racine disque locale (répertoire isolé hors de MEDIA_DIR pour les fichiers privés)."""
    pub_root = Path(settings.MEDIA_DIR).resolve()
    if private:
        return pub_root.parent / f"{pub_root.name}_private"
    return pub_root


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
    cleaned = key.strip().replace("\\", "/").lstrip("/")
    parts = [p for p in cleaned.split("/") if p and p not in (".", "..")]
    return "/".join(parts)


def _build_public_url(key: str, *, private: bool = False) -> str:
    """Construit l'URL d'accès (/api/media/private/... pour privé, r2.dev ou /media/... pour public)."""
    clean_k = _clean_key(key)
    if private:
        return f"/api/media/private/{clean_k}"
    base = settings.R2_PUBLIC_BASE_URL.strip().rstrip("/")
    if is_r2_configured() and base:
        return f"{base}/{clean_k}"
    prefix = settings.MEDIA_URL_PREFIX.strip().rstrip("/") or "/media"
    return f"{prefix}/{clean_k}"


def extract_key_from_url(url_or_key: str) -> str | None:
    """Extrait la clé d'objet relative depuis une URL R2, /api/media/private/..., /media/... ou une clé."""
    raw = (url_or_key or "").strip()
    if not raw:
        return None
    if raw.startswith("/api/media/private/"):
        return _clean_key(raw[len("/api/media/private/") :])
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
    private: bool = False,
) -> str:
    """Stocke des octets dans Cloudflare R2 (public ou privé) ou sur disque local isolé."""
    clean_k = _clean_key(key)
    if not clean_k:
        raise ValueError("Clé de stockage vide")

    if is_r2_configured():
        bucket = _resolve_bucket(private=private)
        client = _get_r2_client()
        client.put_object(
            Bucket=bucket,
            Key=clean_k,
            Body=data,
            ContentType=content_type,
            CacheControl="private, no-store" if private else cache_control,
        )
        return _build_public_url(clean_k, private=private)

    root_dir = os.path.realpath(_local_root(private=private))
    full_path = os.path.normpath(os.path.join(root_dir, clean_k))
    if not full_path.startswith(root_dir + os.sep):
        raise ValueError("Chemin de stockage non autorisé")
    target = Path(full_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return _build_public_url(clean_k, private=private)


def get_bytes(key: str, *, private: bool = False) -> bytes | None:
    """Lit les octets d'un objet depuis Cloudflare R2 (public ou privé) ou le disque local."""
    clean_k = _clean_key(key)
    if not clean_k:
        return None

    if is_r2_configured():
        bucket = _resolve_bucket(private=private)
        try:
            client = _get_r2_client()
            resp = client.get_object(Bucket=bucket, Key=clean_k)
            body = resp.get("Body")
            return body.read() if body is not None else None
        except Exception as exc:
            logger.warning("r2_get_object_failed", extra={"key": clean_k, "private": private, "error": type(exc).__name__})
            return None

    root_dir = os.path.realpath(_local_root(private=private))
    full_path = os.path.normpath(os.path.join(root_dir, clean_k))
    if not full_path.startswith(root_dir + os.sep):
        return None
    target = Path(full_path)
    if not target.is_file():
        return None
    return target.read_bytes()


def object_exists(url_or_key: str, *, private: bool = False) -> bool:
    """Vérifie si un objet existe dans Cloudflare R2 (via head_object) ou sur disque local."""
    clean_k = extract_key_from_url(url_or_key)
    if not clean_k:
        return False

    if is_r2_configured():
        bucket = _resolve_bucket(private=private)
        try:
            client = _get_r2_client()
            client.head_object(Bucket=bucket, Key=clean_k)
            return True
        except Exception as exc:
            response = getattr(exc, "response", None)
            if isinstance(response, dict):
                err = response.get("Error") or {}
                code = str(err.get("Code", ""))
                http_status = int((response.get("ResponseMetadata") or {}).get("HTTPStatusCode") or 0)
                if code in {"404", "NoSuchKey", "NotFound"} or http_status == 404:
                    return False
            logger.warning(
                "r2_head_object_failed",
                extra={"key": clean_k, "private": private, "error": type(exc).__name__},
            )
            return False

    root_dir = os.path.realpath(_local_root(private=private))
    full_path = os.path.normpath(os.path.join(root_dir, clean_k))
    if not full_path.startswith(root_dir + os.sep):
        return False
    target = Path(full_path)
    return target.is_file()


def delete_object(url_or_key: str, *, private: bool = False) -> bool:
    """Supprime un objet dans Cloudflare R2 (public ou privé) ou sur disque local."""
    clean_k = extract_key_from_url(url_or_key)
    if not clean_k:
        return False

    if is_r2_configured():
        bucket = _resolve_bucket(private=private)
        try:
            client = _get_r2_client()
            client.delete_object(Bucket=bucket, Key=clean_k)
            return True
        except Exception as exc:
            logger.warning("r2_delete_object_failed", extra={"key": clean_k, "private": private, "error": type(exc).__name__})
            return False

    root_dir = os.path.realpath(_local_root(private=private))
    full_path = os.path.normpath(os.path.join(root_dir, clean_k))
    if not full_path.startswith(root_dir + os.sep):
        return False
    target = Path(full_path)
    try:
        if target.is_file():
            target.unlink()
            return True
    except OSError:
        return False
    return False


def _paginate_r2_objects(client: Any, *, bucket: str, prefix: str) -> list[dict[str, Any]]:
    """Parcourt toutes les pages S3/R2 via NextContinuationToken."""
    collected: list[dict[str, Any]] = []
    continuation_token: str | None = None
    while True:
        params: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
        if continuation_token:
            params["ContinuationToken"] = continuation_token
        resp = client.list_objects_v2(**params)
        contents = resp.get("Contents") or []
        collected.extend(contents)
        if not resp.get("IsTruncated"):
            break
        continuation_token = resp.get("NextContinuationToken")
        if not continuation_token:
            break
    return collected


def list_keys(prefix: str = "", *, private: bool = False) -> list[str]:
    """Liste toutes les clés d'objets sous un préfixe donné (pagination complète R2 ou disque local)."""
    clean_prefix = _clean_key(prefix)
    if is_r2_configured():
        bucket = _resolve_bucket(private=private)
        try:
            client = _get_r2_client()
            contents = _paginate_r2_objects(
                client,
                bucket=bucket,
                prefix=f"{clean_prefix}/" if clean_prefix else "",
            )
            return [str(item["Key"]) for item in contents if item.get("Key")]
        except Exception as exc:
            logger.warning("r2_list_objects_failed", extra={"prefix": clean_prefix, "private": private, "error": type(exc).__name__})
            return []

    root = _local_root(private=private)
    base_dir = root / clean_prefix if clean_prefix else root
    if not base_dir.is_dir():
        return []
    return [str(p.relative_to(root)).replace("\\", "/") for p in sorted(base_dir.rglob("*")) if p.is_file()]


def list_objects_meta(prefix: str = "", *, private: bool = False) -> list[dict[str, Any]]:
    """Liste tous les objets avec taille et date de modification (triés du plus récent au plus ancien)."""
    clean_prefix = _clean_key(prefix)
    if is_r2_configured():
        bucket = _resolve_bucket(private=private)
        try:
            client = _get_r2_client()
            contents = _paginate_r2_objects(
                client,
                bucket=bucket,
                prefix=f"{clean_prefix}/" if clean_prefix else "",
            )
            items: list[dict[str, Any]] = []
            for item in contents:
                k = item.get("Key")
                if not k:
                    continue
                lm = item.get("LastModified")
                items.append(
                    {
                        "key": str(k),
                        "size_bytes": int(item.get("Size") or 0),
                        "last_modified": lm.timestamp() if (lm is not None and hasattr(lm, "timestamp")) else 0.0,
                    }
                )
            items.sort(key=lambda x: (-float(x["last_modified"]), str(x["key"])))
            return items
        except Exception as exc:
            logger.warning("r2_list_objects_meta_failed", extra={"prefix": clean_prefix, "private": private, "error": type(exc).__name__})
            return []

    root = _local_root(private=private)
    base_dir = root / clean_prefix if clean_prefix else root
    if not base_dir.is_dir():
        return []
    local_items = [
        {
            "key": str(p.relative_to(root)).replace("\\", "/"),
            "size_bytes": p.stat().st_size,
            "last_modified": p.stat().st_mtime,
        }
        for p in base_dir.rglob("*")
        if p.is_file()
    ]
    local_items.sort(key=lambda x: (-float(x["last_modified"]), str(x["key"])))
    return local_items


def generate_presigned_url(key: str, *, private: bool = True, expires_in: int = 300) -> str | None:
    """Génère une URL signée temporaire (par défaut 5 min) pour un objet du bucket R2."""
    clean_k = extract_key_from_url(key)
    if not clean_k or not is_r2_configured():
        return None
    bucket = _resolve_bucket(private=private)
    try:
        client = _get_r2_client()
        return str(
            client.generate_presigned_url(
                "get_object",
                Params={"Bucket": bucket, "Key": clean_k},
                ExpiresIn=max(60, min(3600, int(expires_in))),
            )
        )
    except Exception as exc:
        logger.warning("r2_presigned_url_failed", extra={"key": clean_k, "error": type(exc).__name__})
        return None
