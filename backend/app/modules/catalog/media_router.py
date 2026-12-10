"""Routeur REST pour l'upload, la consultation de la galerie et la suppression de médias.

Expose les endpoints permettant à l'administrateur de téléverser des photos
produits, promotions ou réalisations (compressées en WebP) et aux visiteurs
de consulter la galerie publique des réalisations.
"""

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_staff, require_permission
from app.core import storage_service
from app.core.database import get_db
from app.models import AuditLog, Product, ProductImage, User
from app.modules.catalog import service as media_service
from app.modules.catalog.permissions import MEDIA_DELETE, MEDIA_DELIVERY_PROOF, MEDIA_UPLOAD
from app.modules.catalog.schemas import ProductImageOut, ProductImageUpdate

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


@router.post(
    "/products/{product_id}/images",
    response_model=ProductImageOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_product_gallery_image(
    product_id: int,
    file: UploadFile = File(...),
    alt_text: str | None = Query(default=None, max_length=200),
    display_order: int = Query(default=0, ge=0),
    is_primary: bool = Query(default=False),
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(MEDIA_UPLOAD)),
):
    """Ajoute une photo à la galerie multi-photos d'un produit (0, 1 ou N photos possibles)."""
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")

    result = await media_service.process_and_save_image(file=file, folder="products")
    url = str(result["url"])
    existing_images = list(
        db.scalars(select(ProductImage).where(ProductImage.product_id == product_id)).all()
    )
    should_be_primary = is_primary or (len(existing_images) == 0 and not product.image_url)
    if should_be_primary:
        for img in existing_images:
            img.is_primary = False
        product.image_url = url

    new_img = ProductImage(
        product_id=product_id,
        url=url,
        alt_text=alt_text.strip() if alt_text else None,
        display_order=display_order,
        is_primary=should_be_primary,
    )
    db.add(new_img)
    db.flush()
    db.add(
        AuditLog(
            user_id=admin.id,
            action="add_product_image",
            entity_type="product_image",
            entity_id=str(new_img.id),
            details=f"product_id={product_id}, primary={should_be_primary}, url={url}",
        )
    )
    db.commit()
    db.refresh(new_img)
    return new_img


@router.patch("/products/{product_id}/images/{image_id}", response_model=ProductImageOut)
def update_product_gallery_image(
    product_id: int,
    image_id: int,
    payload: ProductImageUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(MEDIA_UPLOAD)),
):
    """Met à jour l'ordre, le texte alternatif ou promeut une photo en image principale du produit."""
    img = db.scalar(
        select(ProductImage).where(ProductImage.id == image_id, ProductImage.product_id == product_id)
    )
    if img is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo produit introuvable")

    updates = payload.model_dump(exclude_unset=True)
    if updates.get("is_primary") is True:
        others = list(
            db.scalars(
                select(ProductImage).where(
                    ProductImage.product_id == product_id,
                    ProductImage.id != image_id,
                )
            ).all()
        )
        for other in others:
            other.is_primary = False
        product = db.get(Product, product_id)
        if product is not None:
            product.image_url = img.url

    for field, value in updates.items():
        setattr(img, field, value)
    db.add(
        AuditLog(
            user_id=admin.id,
            action="update_product_image",
            entity_type="product_image",
            entity_id=str(img.id),
            details=f"product_id={product_id}, fields={sorted(updates.keys())}",
        )
    )
    db.commit()
    db.refresh(img)
    return img


@router.delete("/products/{product_id}/images/{image_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_product_gallery_image(
    product_id: int,
    image_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(MEDIA_DELETE)),
):
    """Supprime une photo d'un produit et promeut automatiquement la photo suivante si c'était la principale."""
    img = db.scalar(
        select(ProductImage).where(ProductImage.id == image_id, ProductImage.product_id == product_id)
    )
    if img is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo produit introuvable")

    was_primary = img.is_primary
    img_url = img.url
    filename = img_url.rsplit("/", 1)[-1]
    if media_service.SAFE_FILENAME_PATTERN.match(filename):
        try:
            media_service.delete_image(folder="products", filename=filename)
        except HTTPException:
            pass

    db.delete(img)
    db.flush()

    product = db.get(Product, product_id)
    if product is not None and (was_primary or product.image_url == img_url):
        next_img = db.scalar(
            select(ProductImage)
            .where(ProductImage.product_id == product_id)
            .order_by(ProductImage.display_order.asc(), ProductImage.id.asc())
            .limit(1)
        )
        if next_img is not None:
            next_img.is_primary = True
            product.image_url = next_img.url
        else:
            product.image_url = None

    db.add(
        AuditLog(
            user_id=admin.id,
            action="delete_product_image",
            entity_type="product_image",
            entity_id=str(image_id),
            details=f"product_id={product_id}, url={img_url}",
        )
    )
    db.commit()


@router.get("/gallery", response_model=list[GalleryItemOut])
def list_gallery_images(
    skip: int = 0,
    limit: int = Query(default=50, le=200),
):
    """Retourne la liste publique paginée des photos de réalisations disponibles dans la galerie."""
    items = media_service.list_folder_images("gallery")[skip : skip + limit]
    return [GalleryItemOut(**item) for item in items]


PRIVATE_MEDIA_RBAC: dict[str, frozenset[str]] = {
    "custom_orders/": frozenset({"admin", "commercial", "production"}),
    "proofs/": frozenset({"admin", "commercial", "livreur"}),
    "invoices/": frozenset({"admin", "stocks_finances", "commercial"}),
}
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
    staff: User = Depends(get_current_staff),
):
    """Sert un fichier privé au personnel authentifié selon la matrice RBAC par préfixe."""
    clean_k = storage_service._clean_key(key)
    allowed_roles = next(
        (roles for prefix, roles in PRIVATE_MEDIA_RBAC.items() if clean_k.startswith(prefix)),
        None,
    )
    if not clean_k or allowed_roles is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès au fichier privé non autorisé")
    if not (allowed_roles & set(staff.role_codes)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Votre rôle ne permet pas d'accéder à cette catégorie de fichier privé.",
        )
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
    """Supprime une image enregistrée et nettoie les références Product.image_url associées."""
    media_service.delete_image(folder=folder, filename=filename)
    if folder.strip().lower() == "products":
        affected = list(
            db.scalars(
                select(Product).where(Product.image_url.like(f"%/{filename}"))
            ).all()
        )
        for prod in affected:
            prod.image_url = None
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

