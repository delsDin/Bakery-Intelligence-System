"""Routeur REST pour l'upload, la consultation de la galerie et la suppression de médias.

Expose les endpoints permettant à l'administrateur de téléverser des photos
produits, promotions ou réalisations (compressées en WebP) et aux visiteurs
de consulter la galerie publique des réalisations.
"""

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_current_staff, require_permission
from app.core import storage_service
from app.core.database import get_db
from app.models import AuditLog, Product, User
from app.modules.catalog import service as media_service
from app.modules.catalog.permissions import MEDIA_DELETE, MEDIA_DELIVERY_PROOF, MEDIA_UPLOAD

router = APIRouter(prefix="/api/media", tags=["Médias et Galerie"])


class MediaUploadOut(BaseModel):
    """Schéma de réponse après upload et compression d'une image."""

    filename: str
    folder: str
    url: str
    content_type: str
    width: int
    height: int
    size_bytes: int


class GalleryItemOut(BaseModel):
    """Schéma d'un élément de la galerie publique."""

    filename: str
    folder: str
    url: str
    size_bytes: int


@router.post("/upload", response_model=MediaUploadOut, status_code=status.HTTP_201_CREATED)
async def upload_image(
    folder: str = Query(default="gallery", description="Dossier cible : products, gallery ou promotions"),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(MEDIA_UPLOAD)),
):
    """Téléverse et compresse une image en WebP dans le dossier demandé."""
    result = await media_service.process_and_save_image(file=file, folder=folder)
    db.add(
        AuditLog(
            user_id=admin.id,
            action="upload_media",
            entity_type="media",
            entity_id=str(result["filename"]),
            details=f"folder={result['folder']}, size={result['size_bytes']}",
        )
    )
    db.commit()
    return MediaUploadOut(**result)


@router.post("/delivery-proof", response_model=MediaUploadOut, status_code=status.HTTP_201_CREATED)
async def upload_delivery_proof(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(MEDIA_DELIVERY_PROOF)),
):
    """Téléverse une photo preuve de livraison (compressée en WebP) dans le dossier proofs."""
    result = await media_service.process_and_save_image(file=file, folder="proofs")
    db.add(
        AuditLog(
            user_id=staff.id,
            action="upload_delivery_proof",
            entity_type="media",
            entity_id=str(result["filename"]),
            details=f"folder=proofs, size={result['size_bytes']}",
        )
    )
    db.commit()
    return MediaUploadOut(**result)


@router.post(
    "/products/{product_id}/image",
    response_model=MediaUploadOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_product_image(
    product_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(MEDIA_UPLOAD)),
):
    """Téléverse l'image d'un produit, la compresse en WebP et met à jour product.image_url."""
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")

    old_url = product.image_url
    result = await media_service.process_and_save_image(file=file, folder="products")
    product.image_url = str(result["url"])
    db.add(
        AuditLog(
            user_id=admin.id,
            action="upload_product_image",
            entity_type="product",
            entity_id=str(product.id),
            details=f"url={product.image_url}",
        )
    )
    db.commit()

    # Supprime l'ancienne image afin d'éviter l'accumulation de fichiers orphelins (local ou R2)
    if old_url:
        old_filename = old_url.rsplit("/", 1)[-1]
        if old_filename != result["filename"] and media_service.SAFE_FILENAME_PATTERN.match(old_filename):
            try:
                media_service.delete_image(folder="products", filename=old_filename)
            except HTTPException:
                pass

    return MediaUploadOut(**result)


@router.get("/gallery", response_model=list[GalleryItemOut])
def list_gallery_images(
    skip: int = 0,
    limit: int = Query(default=50, le=200),
):
    """Retourne la liste publique paginée des photos de réalisations disponibles dans la galerie."""
    items = media_service.list_folder_images("gallery")[skip : skip + limit]
    return [GalleryItemOut(**item) for item in items]


PRIVATE_MEDIA_PREFIXES = ("custom_orders/", "proofs/", "invoices/")
PRIVATE_MIME_MAP = {
    ".webp": "image/webp",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".pdf": "application/pdf",
}


@router.get("/private/{key:path}")
def get_private_media_object(
    key: str,
    _: User = Depends(get_current_staff),
):
    """Sert un fichier privé (photo modèle sur mesure, preuve de livraison, facture) au personnel authentifié."""
    clean_k = storage_service._clean_key(key)
    if not clean_k or not clean_k.startswith(PRIVATE_MEDIA_PREFIXES):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès au fichier privé non autorisé")
    raw = storage_service.get_bytes(clean_k, private=True)
    if raw is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fichier privé introuvable")
    ext = "." + clean_k.rsplit(".", 1)[-1].lower() if "." in clean_k else ""
    media_type = PRIVATE_MIME_MAP.get(ext, "application/octet-stream")
    return Response(content=raw, media_type=media_type, headers={"Cache-Control": "private, max-age=300"})


@router.delete("/{folder}/{filename}", status_code=status.HTTP_204_NO_CONTENT)
def delete_media_image(
    folder: str,
    filename: str,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(MEDIA_DELETE)),
):
    """Supprime une image précédemment enregistrée dans le stockage média."""
    media_service.delete_image(folder=folder, filename=filename)
    db.add(
        AuditLog(
            user_id=admin.id,
            action="delete_media",
            entity_type="media",
            entity_id=filename,
            details=f"folder={folder}",
        )
    )
    db.commit()

