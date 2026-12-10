"""Routeur REST pour l'upload, la galerie, les multi-photos produits et la suppression de médias.

Garantit la synchronisation stricte entre Product.image_url et la table product_images,
la suppression physique uniquement après commit DB, le RBAC par préfixe sur les médias
privés et le routage double bucket Cloudflare R2.
"""

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_staff, require_permission
from app.core import storage_service
from app.core.database import get_db
from app.models import AuditLog, Product, ProductImage, User
from app.modules.catalog import service as media_service
from app.modules.catalog.permissions import MEDIA_DELETE, MEDIA_DELIVERY_PROOF, MEDIA_UPLOAD
from app.modules.catalog.schemas import ProductImageOut, ProductImageUpdate

router = APIRouter(prefix="/api/media", tags=["Médias et Galerie"])

PUBLIC_UPLOAD_FOLDERS: frozenset[str] = frozenset({"products", "gallery", "promotions"})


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


def _try_delete_uploaded_file(folder: str, filename: str) -> None:
    """Nettoie un fichier fraîchement uploadé si le commit DB échoue afin d'éviter un fichier orphelin."""
    try:
        media_service.delete_image(folder=folder, filename=filename)
    except Exception:
        pass


def _safe_delete_unreferenced_product_file(db: Session, url: str | None) -> None:
    """Supprime un fichier WebP produit géré uniquement s'il n'est plus référencé en base."""
    filename = media_service.extract_managed_product_filename(url)
    if not filename:
        return
    still_in_product = db.scalar(select(Product.id).where(Product.image_url == url).limit(1))
    still_in_gallery = db.scalar(select(ProductImage.id).where(ProductImage.url == url).limit(1))
    if still_in_product is None and still_in_gallery is None:
        try:
            media_service.delete_image(folder="products", filename=filename)
        except HTTPException:
            pass


def _sync_primary_image_for_product(
    db: Session,
    product: Product,
    *,
    prefer_other_than_id: int | None = None,
) -> None:
    """Garantit la cohérence entre product.image_url et l'image principale de product_images."""
    next_img: ProductImage | None = None
    if prefer_other_than_id is not None:
        next_img = db.scalar(
            select(ProductImage)
            .where(
                ProductImage.product_id == product.id,
                ProductImage.id != prefer_other_than_id,
            )
            .order_by(ProductImage.is_primary.desc(), ProductImage.display_order.asc(), ProductImage.id.asc())
            .limit(1)
        )
    if next_img is None:
        next_img = db.scalar(
            select(ProductImage)
            .where(ProductImage.product_id == product.id)
            .order_by(ProductImage.is_primary.desc(), ProductImage.display_order.asc(), ProductImage.id.asc())
            .limit(1)
        )
    if next_img is not None:
        next_img.is_primary = True
        product.image_url = next_img.url
    else:
        product.image_url = None


@router.post("/upload", response_model=MediaUploadOut, status_code=status.HTTP_201_CREATED)
async def upload_image(
    folder: str = Query(default="gallery", description="Dossier cible : products, gallery ou promotions"),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(MEDIA_UPLOAD)),
):
    """Téléverse et compresse une image en WebP dans un dossier public autorisé."""
    if folder.strip().lower() not in PUBLIC_UPLOAD_FOLDERS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Dossier cible invalide. Valeurs autorisées : gallery, products, promotions.",
        )
    result = await media_service.process_and_save_image(file=file, folder=folder)
    try:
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
    except Exception:
        db.rollback()
        _try_delete_uploaded_file(folder=str(result["folder"]), filename=str(result["filename"]))
        raise
    return MediaUploadOut(**result)


@router.post("/delivery-proof", response_model=MediaUploadOut, status_code=status.HTTP_201_CREATED)
async def upload_delivery_proof(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(MEDIA_DELIVERY_PROOF)),
):
    """Téléverse une photo preuve de livraison (compressée en WebP) dans le dossier privé proofs."""
    result = await media_service.process_and_save_image(file=file, folder="proofs")
    try:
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
    except Exception:
        db.rollback()
        _try_delete_uploaded_file(folder="proofs", filename=str(result["filename"]))
        raise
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
    """Téléverse l'image principale d'un produit et maintient la cohérence avec product_images."""
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")

    old_url = product.image_url
    result = await media_service.process_and_save_image(file=file, folder="products")
    new_url = str(result["url"])
    replaced_old_url: str | None = None

    try:
        product.image_url = new_url
        # Synchronise la galerie product_images (remplace l'ancienne image principale si présente)
        existing_images = list(
            db.scalars(select(ProductImage).where(ProductImage.product_id == product_id)).all()
        )
        replaced_row = next((img for img in existing_images if img.is_primary or img.url == old_url), None)
        replaced_old_url = replaced_row.url if replaced_row is not None else None
        for img in existing_images:
            img.is_primary = False
        db.flush()
        if replaced_row is not None:
            replaced_row.url = new_url
            replaced_row.is_primary = True
        else:
            db.add(
                ProductImage(
                    product_id=product_id,
                    url=new_url,
                    display_order=0,
                    is_primary=True,
                )
            )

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
    except IntegrityError as exc:
        db.rollback()
        _try_delete_uploaded_file(folder="products", filename=str(result["filename"]))
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflit concurrent lors de la mise à jour de la photo principale du produit.",
        ) from exc
    except Exception:
        db.rollback()
        _try_delete_uploaded_file(folder="products", filename=str(result["filename"]))
        raise

    for stale_url in {old_url, replaced_old_url}:
        if stale_url and stale_url != new_url:
            _safe_delete_unreferenced_product_file(db, stale_url)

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

    old_url = product.image_url
    result = await media_service.process_and_save_image(file=file, folder="products")
    url = str(result["url"])
    should_be_primary = False

    try:
        existing_images = list(
            db.scalars(select(ProductImage).where(ProductImage.product_id == product_id)).all()
        )
        # Si le produit avait déjà une image_url sans ligne ProductImage, on l'importe pour garder la galerie cohérente
        if len(existing_images) == 0 and product.image_url and not is_primary:
            legacy_img = ProductImage(
                product_id=product_id,
                url=product.image_url,
                display_order=0,
                is_primary=True,
            )
            db.add(legacy_img)
            db.flush()
            existing_images.append(legacy_img)

        should_be_primary = is_primary or len(existing_images) == 0
        if should_be_primary:
            for img in existing_images:
                img.is_primary = False
            db.flush()
            product.image_url = url

        clean_alt = alt_text.strip() if alt_text else None
        new_img = ProductImage(
            product_id=product_id,
            url=url,
            alt_text=clean_alt or None,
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
    except IntegrityError as exc:
        db.rollback()
        _try_delete_uploaded_file(folder="products", filename=str(result["filename"]))
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflit concurrent lors de l'ajout de la photo produit.",
        ) from exc
    except Exception:
        db.rollback()
        _try_delete_uploaded_file(folder="products", filename=str(result["filename"]))
        raise

    if should_be_primary and old_url and old_url != url:
        _safe_delete_unreferenced_product_file(db, old_url)

    return new_img


@router.patch("/products/{product_id}/images/{image_id}", response_model=ProductImageOut)
def update_product_gallery_image(
    product_id: int,
    image_id: int,
    payload: ProductImageUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(MEDIA_UPLOAD)),
):
    """Met à jour l'ordre, le texte alternatif ou le statut principal d'une photo produit."""
    img = db.scalar(
        select(ProductImage).where(ProductImage.id == image_id, ProductImage.product_id == product_id)
    )
    if img is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo produit introuvable")

    was_primary = img.is_primary
    updates = payload.model_dump(exclude_unset=True)
    product = db.get(Product, product_id)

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
        db.flush()
        if product is not None:
            product.image_url = img.url

    for field, value in updates.items():
        setattr(img, field, value)

    if updates.get("is_primary") is False and was_primary and product is not None:
        db.flush()
        _sync_primary_image_for_product(db, product, prefer_other_than_id=image_id)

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
    """Supprime une photo produit en base, promeut la suivante, puis supprime le fichier après commit."""
    img = db.scalar(
        select(ProductImage).where(ProductImage.id == image_id, ProductImage.product_id == product_id)
    )
    if img is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo produit introuvable")

    was_primary = img.is_primary
    img_url = img.url
    db.delete(img)
    db.flush()

    product = db.get(Product, product_id)
    if product is not None and (was_primary or product.image_url == img_url):
        _sync_primary_image_for_product(db, product)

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
    _safe_delete_unreferenced_product_file(db, img_url)


@router.get("/gallery", response_model=list[GalleryItemOut])
def list_gallery_images(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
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
    """Supprime une image enregistrée, nettoie product_images/image_url et promeut la photo suivante."""
    safe_folder = media_service.validate_folder(folder)
    if not media_service.SAFE_FILENAME_PATTERN.match(filename):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Nom de fichier invalide.")

    # Vérifier existence avant modification DB, puis supprimer physiquement uniquement après commit
    if not media_service.image_exists(folder=safe_folder, filename=filename):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image introuvable.")

    if safe_folder == "products":
        affected_product_ids: set[int] = set()
        gallery_rows = [
            row
            for row in db.scalars(select(ProductImage).where(ProductImage.url.like(f"%/{filename}"))).all()
            if media_service.extract_managed_product_filename(row.url) == filename
        ]
        for row in gallery_rows:
            affected_product_ids.add(row.product_id)
            db.delete(row)
        for prod in db.scalars(select(Product).where(Product.image_url.like(f"%/{filename}"))).all():
            if media_service.extract_managed_product_filename(prod.image_url) == filename:
                affected_product_ids.add(prod.id)
        db.flush()
        for pid in affected_product_ids:
            prod = db.get(Product, pid)
            if prod is not None:
                _sync_primary_image_for_product(db, prod)

    db.add(
        AuditLog(
            user_id=admin.id,
            action="delete_media",
            entity_type="media",
            entity_id=filename,
            details=f"folder={safe_folder}",
        )
    )
    db.commit()
    media_service.delete_image(folder=safe_folder, filename=filename)
