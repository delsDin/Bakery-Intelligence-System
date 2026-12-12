"""Service de gestion, validation et compression WebP des médias.

Ce module gère la validation des fichiers images envoyés (type MIME, taille,
décodage réel via Pillow), leur redimensionnement proportionnel, leur conversion
en WebP et leur stockage sécurisé dans un sous-dossier autorisé.
"""

import asyncio
from io import BytesIO
import os
from pathlib import Path
import re
import secrets
from typing import TypedDict

from fastapi import HTTPException, UploadFile, status
from PIL import Image, ImageOps, UnidentifiedImageError

from app.core import storage_service
from app.core.config import settings

ALLOWED_MIME_TYPES: frozenset[str] = frozenset({"image/jpeg", "image/png", "image/webp"})
ALLOWED_FOLDERS: frozenset[str] = frozenset({"products", "gallery", "promotions", "proofs"})
ALLOWED_FOLDERS_MAP: dict[str, str] = {name: name for name in ALLOWED_FOLDERS}
SAFE_FILENAME_PATTERN = re.compile(r"^[a-f0-9]{24}\.webp$")
MAX_IMAGE_PIXELS = 25_000_000
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS


class UploadedImageResult(TypedDict):
    """Métadonnées retournées après enregistrement et compression WebP d'une image."""

    filename: str
    folder: str
    url: str
    content_type: str
    width: int
    height: int
    size_bytes: int


class GalleryImageItem(TypedDict):
    """Métadonnées d'une image listée dans un dossier média."""

    filename: str
    folder: str
    url: str
    size_bytes: int


def get_media_root() -> Path:
    """Retourne le chemin racine du répertoire média et le crée si nécessaire."""
    root = Path(settings.MEDIA_DIR).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def validate_folder(folder: str) -> str:
    """Vérifie que le dossier cible fait partie de la liste blanche autorisée."""
    normalized = folder.strip().lower()
    canonical = ALLOWED_FOLDERS_MAP.get(normalized)
    if canonical is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Dossier cible invalide. Valeurs autorisées : {', '.join(sorted(ALLOWED_FOLDERS))}.",
        )
    return canonical


def _encode_and_store_webp(raw_bytes: bytes, safe_folder: str) -> UploadedImageResult:
    """Exécute le décodage Pillow, la conversion WebP et le stockage (exécuté hors event loop)."""
    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            if img.width * img.height > MAX_IMAGE_PIXELS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Résolution d'image excessive (limite de sécurité dépassée).",
                )
            # Corrige l'orientation EXIF des photos prises sur smartphone
            image = ImageOps.exif_transpose(img)
            # Préserve la transparence (RGBA) ou convertit en RGB standard
            if image.mode not in ("RGB", "RGBA"):
                image = image.convert("RGBA" if "A" in image.getbands() else "RGB")

            max_dim = settings.IMAGE_MAX_DIMENSION
            image.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            width, height = image.size

            output_buffer = BytesIO()
            image.save(
                output_buffer,
                format="WEBP",
                quality=settings.IMAGE_WEBP_QUALITY,
                method=6,
            )
            webp_bytes = output_buffer.getvalue()
    except Image.DecompressionBombError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Image rejetée : résolution excessive (protection anti-bombe de décompression).",
        ) from exc
    except (UnidentifiedImageError, OSError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Le contenu du fichier ne correspond pas à une image valide.",
        ) from exc

    filename = f"{secrets.token_hex(12)}.webp"
    is_private = safe_folder == "proofs"
    public_url = storage_service.upload_bytes(
        webp_bytes,
        key=f"{safe_folder}/{filename}",
        content_type="image/webp",
        private=is_private,
    )

    return {
        "filename": filename,
        "folder": safe_folder,
        "url": public_url,
        "content_type": "image/webp",
        "width": width,
        "height": height,
        "size_bytes": len(webp_bytes),
    }


async def process_and_save_image(file: UploadFile, folder: str) -> UploadedImageResult:
    """Valide, redimensionne, compresse en WebP et enregistre une image uploadée sans bloquer l'event loop."""
    safe_folder = validate_folder(folder)

    if file.content_type not in ALLOWED_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Format d'image non supporté. Formats acceptés : JPEG, PNG, WebP.",
        )

    max_bytes = settings.max_upload_size_bytes
    raw_bytes = await file.read(max_bytes + 1)
    if not raw_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Le fichier envoyé est vide.",
        )
    if len(raw_bytes) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Image trop volumineuse. Taille maximale autorisée : {settings.MAX_UPLOAD_SIZE_MB} Mo.",
        )

    return await asyncio.to_thread(_encode_and_store_webp, raw_bytes, safe_folder)


def list_folder_images(folder: str) -> list[GalleryImageItem]:
    """Liste les images WebP présentes dans un dossier média autorisé."""
    safe_folder = validate_folder(folder)
    if storage_service.is_r2_configured():
        meta_items = storage_service.list_objects_meta(safe_folder, private=(safe_folder == "proofs"))
        items: list[GalleryImageItem] = []
        for entry in meta_items:
            k = str(entry["key"])
            name = k.rsplit("/", 1)[-1]
            if SAFE_FILENAME_PATTERN.match(name):
                items.append(
                    {
                        "filename": name,
                        "folder": safe_folder,
                        "url": storage_service._build_public_url(k, private=(safe_folder == "proofs")),
                        "size_bytes": int(entry["size_bytes"]),
                    }
                )
        return items

    target_dir = get_media_root() / safe_folder
    if not target_dir.exists():
        return []

    prefix = settings.MEDIA_URL_PREFIX.rstrip("/")
    files = sorted(
        (p for p in target_dir.iterdir() if p.is_file() and SAFE_FILENAME_PATTERN.match(p.name)),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return [
        {
            "filename": p.name,
            "folder": safe_folder,
            "url": f"{prefix}/{safe_folder}/{p.name}",
            "size_bytes": p.stat().st_size,
        }
        for p in files
    ]


def extract_managed_product_filename(url: str | None) -> str | None:
    """Retourne le nom de fichier WebP uniquement si l'URL pointe vers un objet géré products/{filename}."""
    if not url:
        return None
    key = storage_service.extract_key_from_url(url)
    if not key or not key.startswith("products/"):
        return None
    filename = key[len("products/") :]
    if not SAFE_FILENAME_PATTERN.match(filename):
        return None
    return filename


def image_exists(folder: str, filename: str) -> bool:
    """Vérifie si une image WebP existe avant suppression (R2 via head_object ou mode local)."""
    safe_folder = validate_folder(folder)
    if not SAFE_FILENAME_PATTERN.match(filename):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nom de fichier invalide.",
        )
    is_private = safe_folder == "proofs"
    return storage_service.object_exists(f"{safe_folder}/{filename}", private=is_private)


def delete_image(folder: str, filename: str) -> None:
    """Supprime de manière sécurisée une image WebP précédemment enregistrée."""
    safe_folder = validate_folder(folder)
    if not SAFE_FILENAME_PATTERN.match(filename):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nom de fichier invalide.",
        )

    is_private = safe_folder == "proofs"
    if storage_service.is_r2_configured():
        storage_service.delete_object(f"{safe_folder}/{filename}", private=is_private)
        return

    base_dir = os.path.realpath(storage_service._local_root(private=is_private) / safe_folder)
    full_path = os.path.normpath(os.path.join(base_dir, filename))
    if not full_path.startswith(base_dir + os.sep):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nom de fichier invalide.",
        )
    target_path = Path(full_path)
    if not target_path.exists() or not target_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Image introuvable.",
        )
    target_path.unlink()

