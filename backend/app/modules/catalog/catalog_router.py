"""Routeur REST du catalogue produits, des catégories, options et recommandations.

Expose la consultation publique (sans coûts internes ni options inactives) des
catégories, produits (par ID ou par slug) et recommandations complémentaires,
ainsi que le CRUD administrateur complet journalisé dans AuditLog.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.security import HTTPAuthorizationCredentials
import jwt
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import bearer_scheme, require_permission
from app.core.database import get_db
from app.core.permissions import permission_registry
from app.core.security import decode_access_token
from app.models import AuditLog, Category, Product, ProductImage, ProductOption, User
from app.modules.analytics_ml import ml_service
from app.modules.analytics_ml.schemas import ProductRecommendationOut
from app.modules.catalog import service as media_service
from app.modules.catalog.media_router import (
    _safe_delete_unreferenced_product_file,
    _sync_primary_image_for_product,
)
from app.modules.catalog.permissions import CATALOG_MANAGE
from app.modules.catalog.schemas import (
    CategoryCreate,
    CategoryOut,
    CategoryUpdate,
    ProductCreate,
    ProductOptionCreate,
    ProductOptionOut,
    ProductOptionUpdate,
    ProductOut,
    ProductPublicOut,
    ProductUpdate,
)

router = APIRouter(tags=["Catalogue"])


def _get_optional_catalog_admin(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User | None:
    """Retourne l'utilisateur personnel s'il dispose de catalog:manage, sinon None."""
    if credentials is None:
        return None
    try:
        payload = decode_access_token(credentials.credentials, expected_type="access")
    except jwt.PyJWTError:
        return None
    if payload.get("account_type") != "staff":
        return None
    user = db.get(User, int(payload["sub"]))
    if user is None or not user.is_active or payload.get("tv") != user.token_version:
        return None
    if not permission_registry.has_permission(user.role_codes, CATALOG_MANAGE):
        return None
    return user


def _to_public_product(product: Product) -> ProductPublicOut:
    """Sérialise un produit pour l'API publique (sans packaging_cost, options actives uniquement)."""
    return ProductPublicOut.from_product(product)


def _assert_no_active_products_in_category(db: Session, category_id: int) -> None:
    """Lève 409 Conflict si au moins un produit actif est encore rattaché à la catégorie."""
    active_products_count = int(
        db.scalar(
            select(func.count(Product.id)).where(
                Product.category_id == category_id,
                Product.is_active.is_(True),
            )
        )
        or 0
    )
    if active_products_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Impossible de désactiver cette catégorie : {active_products_count} produit(s) actif(s) y sont rattachés.",
        )


@router.get("/api/categories", response_model=list[CategoryOut])
def list_categories(
    active_only: bool = True,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Retourne les catégories du catalogue (paginées)."""
    stmt = select(Category)
    if active_only:
        stmt = stmt.where(Category.is_active.is_(True))
    return list(db.scalars(stmt.order_by(Category.name).offset(skip).limit(limit)).all())


@router.post("/api/categories", response_model=CategoryOut, status_code=status.HTTP_201_CREATED)
def create_category(
    payload: CategoryCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Crée une nouvelle catégorie de produits avec vérification d'unicité nom/slug et audit."""
    clean_name = payload.name.strip()
    if db.scalar(select(Category).where(Category.slug == payload.slug)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce slug de catégorie existe déjà")
    if db.scalar(select(Category).where(func.lower(Category.name) == clean_name.lower())) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Une catégorie portant ce nom existe déjà")
    category = Category(**{**payload.model_dump(), "name": clean_name})
    db.add(category)
    try:
        db.flush()
        db.add(
            AuditLog(
                user_id=admin.id,
                action="create_category",
                entity_type="category",
                entity_id=str(category.id),
                details=f"name={category.name}, slug={category.slug}",
            )
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflit d'unicité sur la catégorie (nom ou slug déjà utilisé).",
        ) from exc
    db.refresh(category)
    return category


@router.patch("/api/categories/{category_id}", response_model=CategoryOut)
def update_category(
    category_id: int,
    payload: CategoryUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Met à jour une catégorie existante en contrôlant l'unicité du nom."""
    category = db.get(Category, category_id)
    if category is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Catégorie introuvable")
    updates = payload.model_dump(exclude_unset=True)
    if updates.get("is_active") is False and category.is_active:
        _assert_no_active_products_in_category(db, category_id)
    if "name" in updates and updates["name"] is not None:
        clean_name = str(updates["name"]).strip()
        dup = db.scalar(
            select(Category).where(
                func.lower(Category.name) == clean_name.lower(),
                Category.id != category_id,
            )
        )
        if dup is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Une catégorie portant ce nom existe déjà")
        updates["name"] = clean_name
    for field, value in updates.items():
        setattr(category, field, value)
    db.add(
        AuditLog(
            user_id=admin.id,
            action="update_category",
            entity_type="category",
            entity_id=str(category.id),
            details=f"fields={sorted(updates.keys())}",
        )
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflit d'unicité sur la catégorie (nom ou slug déjà utilisé).",
        ) from exc
    db.refresh(category)
    return category


@router.delete("/api/categories/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_category(
    category_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Désactive logiquement une catégorie si aucun produit actif n'y est rattaché."""
    category = db.get(Category, category_id)
    if category is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Catégorie introuvable")
    _assert_no_active_products_in_category(db, category_id)
    category.is_active = False
    db.add(
        AuditLog(
            user_id=admin.id,
            action="delete_category",
            entity_type="category",
            entity_id=str(category.id),
            details=f"name={category.name}",
        )
    )
    db.commit()


def _escape_like(term: str) -> str:
    """Échappe les jokers SQL LIKE (\\, %, _) pour une recherche littérale."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _apply_product_filters_and_sort(
    stmt,
    *,
    category_id: int | None = None,
    q: str | None = None,
    sort_by: Literal["newest", "price_asc", "price_desc", "name_asc", "featured"] = "newest",
):
    """Applique les filtres communs (catégorie, recherche échappée) et le tri sur une requête Product."""
    if category_id is not None:
        stmt = stmt.where(Product.category_id == category_id)
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip())}%"
        stmt = stmt.where(
            or_(
                Product.name.ilike(pattern, escape="\\"),
                Product.description.ilike(pattern, escape="\\"),
            )
        )

    if sort_by == "price_asc":
        return stmt.order_by(Product.base_price.asc(), Product.id.desc())
    if sort_by == "price_desc":
        return stmt.order_by(Product.base_price.desc(), Product.id.desc())
    if sort_by == "name_asc":
        return stmt.order_by(Product.name.asc(), Product.id.desc())
    if sort_by == "featured":
        return stmt.order_by(Product.is_featured.desc(), Product.id.desc())
    return stmt.order_by(Product.id.desc())


@router.get("/api/products", response_model=list[ProductPublicOut])
def list_products(
    category_id: int | None = None,
    featured: bool | None = None,
    is_new: bool | None = None,
    available_only: bool = True,
    include_inactive: bool = False,
    q: str | None = None,
    sort_by: Literal["newest", "price_asc", "price_desc", "name_asc", "featured"] = "newest",
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    admin: User | None = Depends(_get_optional_catalog_admin),
):
    """Liste les produits du catalogue avec filtres, recherche étendue, tri et pagination."""
    stmt = select(Product)
    if not (include_inactive and admin is not None):
        stmt = stmt.join(Category, Product.category_id == Category.id).where(
            Product.is_active.is_(True),
            Category.is_active.is_(True),
        )
    if available_only and not (include_inactive and admin is not None):
        stmt = stmt.where(Product.is_available.is_(True))
    if featured is not None:
        stmt = stmt.where(Product.is_featured.is_(featured))
    if is_new is not None:
        stmt = stmt.where(Product.is_new.is_(is_new))
    stmt = _apply_product_filters_and_sort(stmt, category_id=category_id, q=q, sort_by=sort_by)

    products = list(db.scalars(stmt.offset(skip).limit(limit)).all())
    return [_to_public_product(p) for p in products]


@router.get("/api/catalog/admin/products", response_model=list[ProductOut])
def admin_list_products(
    category_id: int | None = None,
    include_inactive: bool = True,
    q: str | None = None,
    sort_by: Literal["newest", "price_asc", "price_desc", "name_asc", "featured"] = "newest",
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Liste complète back-office des produits (inclut packaging_cost, produits et options inactifs, et multi-photos)."""
    stmt = select(Product)
    if not include_inactive:
        stmt = stmt.where(Product.is_active.is_(True))
    stmt = _apply_product_filters_and_sort(stmt, category_id=category_id, q=q, sort_by=sort_by)

    return list(db.scalars(stmt.offset(skip).limit(limit)).all())


@router.get("/api/catalog/admin/products/{product_id}", response_model=ProductOut)
def admin_get_product(
    product_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Retourne la fiche produit complète pour le formulaire d'édition admin (packaging_cost, options inactives, images)."""
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")
    return product


@router.get("/api/products/by-slug/{slug}", response_model=ProductPublicOut)
def get_product_by_slug(slug: str, db: Session = Depends(get_db)):
    """Retourne le détail public d'un produit actif à partir de son slug."""
    product = db.scalar(
        select(Product)
        .join(Category, Product.category_id == Category.id)
        .where(
            Product.slug == slug.strip().lower(),
            Product.is_active.is_(True),
            Category.is_active.is_(True),
        )
    )
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")
    return _to_public_product(product)


@router.get("/api/products/{product_id}", response_model=ProductPublicOut)
def get_product(product_id: int, db: Session = Depends(get_db)):
    """Retourne le détail public d'un produit actif (sans coût interne et options actives uniquement)."""
    product = db.get(Product, product_id)
    if product is None or not product.is_active or product.category is None or not product.category.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")
    return _to_public_product(product)


@router.get("/api/products/{product_id}/recommendations", response_model=list[ProductRecommendationOut])
def get_product_recommendations(
    product_id: int,
    limit: int = Query(default=5, ge=1, le=20),
    db: Session = Depends(get_db),
):
    """Retourne les produits complémentaires fréquemment achetés avec ce produit (accès public)."""
    return ml_service.recommend_complementary_products(db=db, product_id=product_id, limit=limit)


@router.post("/api/products", response_model=ProductOut, status_code=status.HTTP_201_CREATED)
def create_product(
    payload: ProductCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Crée une fiche produit et ses options de personnalisation."""
    category = db.get(Category, payload.category_id)
    if category is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Catégorie introuvable")
    if not category.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Impossible de créer un produit dans une catégorie inactive.",
        )
    if db.scalar(select(Product).where(Product.slug == payload.slug)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce slug de produit existe déjà")

    data = payload.model_dump(exclude={"options"})
    product = Product(**data)
    for opt in payload.options:
        product.options.append(ProductOption(**opt.model_dump()))
    if product.image_url:
        product.images.append(
            ProductImage(
                url=product.image_url,
                display_order=0,
                is_primary=True,
            )
        )
    db.add(product)
    try:
        db.flush()
        db.add(
            AuditLog(
                user_id=admin.id,
                action="create_product",
                entity_type="product",
                entity_id=str(product.id),
                details=f"name={product.name}, base_price={product.base_price}",
            )
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflit d'unicité sur le produit (slug déjà utilisé).",
        ) from exc
    db.refresh(product)
    return product


@router.patch("/api/products/{product_id}", response_model=ProductOut)
def update_product(
    product_id: int,
    payload: ProductUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Met à jour partiellement une fiche produit, vérifie la catégorie et nettoie l'ancienne image."""
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")
    updates = payload.model_dump(exclude_unset=True)
    if "category_id" in updates and updates["category_id"] is not None:
        target_cat = db.get(Category, int(updates["category_id"]))
        if target_cat is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Catégorie introuvable")
        if not target_cat.is_active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Impossible d'associer un produit à une catégorie inactive.",
            )
    if updates.get("is_active") is True:
        effective_cat_id = int(updates.get("category_id") or product.category_id)
        effective_cat = db.get(Category, effective_cat_id)
        if effective_cat is not None and not effective_cat.is_active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Impossible de réactiver un produit rattaché à une catégorie inactive.",
            )

    old_price = product.base_price
    old_url = product.image_url
    for field, value in updates.items():
        setattr(product, field, value)

    # Synchronise la galerie product_images lorsque image_url est modifié ou effacé via PATCH
    if "image_url" in updates and product.image_url != old_url:
        existing_images = list(
            db.scalars(
                select(ProductImage)
                .where(ProductImage.product_id == product.id)
                .order_by(ProductImage.is_primary.desc(), ProductImage.display_order.asc(), ProductImage.id.asc())
            ).all()
        )
        primary_img = next((img for img in existing_images if img.is_primary), None)
        if product.image_url is None:
            if primary_img is not None:
                db.delete(primary_img)
            elif old_url:
                for img in existing_images:
                    if img.url == old_url:
                        db.delete(img)
            db.flush()
            _sync_primary_image_for_product(db, product)
            db.flush()
        else:
            new_url = product.image_url
            matching_img = next((img for img in existing_images if img.url == new_url), None)
            if matching_img is not None:
                for img in existing_images:
                    if img.id != matching_img.id and img.is_primary:
                        img.is_primary = False
                db.flush()
                matching_img.is_primary = True
            elif primary_img is not None:
                primary_img.url = new_url
            else:
                db.add(
                    ProductImage(
                        product_id=product.id,
                        url=new_url,
                        display_order=0,
                        is_primary=True,
                    )
                )
            db.flush()

    db.add(
        AuditLog(
            user_id=admin.id,
            action="update_product",
            entity_type="product",
            entity_id=str(product.id),
            details=f"fields={sorted(updates.keys())}, price={old_price} vers {product.base_price}",
        )
    )
    db.commit()
    db.refresh(product)

    # Si l'image gérée par le module a été remplacée ou retirée via PATCH, nettoyer uniquement si non référencée ailleurs
    if "image_url" in updates and old_url and old_url != product.image_url:
        _safe_delete_unreferenced_product_file(db, old_url)

    return product


@router.delete("/api/products/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_product(
    product_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Désactive logiquement un produit du catalogue (soft delete) avec journalisation d'audit."""
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")
    product.is_active = False
    product.is_available = False
    db.add(
        AuditLog(
            user_id=admin.id,
            action="delete_product",
            entity_type="product",
            entity_id=str(product.id),
            details=f"name={product.name}",
        )
    )
    db.commit()


@router.post("/api/products/{product_id}/options", response_model=ProductOptionOut, status_code=status.HTTP_201_CREATED)
def add_product_option(
    product_id: int,
    payload: ProductOptionCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Ajoute une option de personnalisation à un produit existant."""
    if db.get(Product, product_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")
    option = ProductOption(product_id=product_id, **payload.model_dump())
    db.add(option)
    db.flush()
    db.add(
        AuditLog(
            user_id=admin.id,
            action="create_product_option",
            entity_type="product_option",
            entity_id=str(option.id),
            details=f"product_id={product_id}, name={option.name}, delta={option.price_delta}",
        )
    )
    db.commit()
    db.refresh(option)
    return option


@router.patch("/api/products/{product_id}/options/{option_id}", response_model=ProductOptionOut)
def update_product_option(
    product_id: int,
    option_id: int,
    payload: ProductOptionUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Met à jour une option de personnalisation existante d'un produit."""
    option = db.scalar(
        select(ProductOption).where(
            ProductOption.id == option_id,
            ProductOption.product_id == product_id,
        )
    )
    if option is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Option produit introuvable")
    updates = payload.model_dump(exclude_unset=True)
    for field, value in updates.items():
        setattr(option, field, value)
    db.add(
        AuditLog(
            user_id=admin.id,
            action="update_product_option",
            entity_type="product_option",
            entity_id=str(option.id),
            details=f"product_id={product_id}, fields={sorted(updates.keys())}",
        )
    )
    db.commit()
    db.refresh(option)
    return option


@router.delete("/api/products/{product_id}/options/{option_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_product_option(
    product_id: int,
    option_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Supprime une option de personnalisation d'un produit."""
    option = db.scalar(
        select(ProductOption).where(
            ProductOption.id == option_id,
            ProductOption.product_id == product_id,
        )
    )
    if option is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Option produit introuvable")
    db.add(
        AuditLog(
            user_id=admin.id,
            action="delete_product_option",
            entity_type="product_option",
            entity_id=str(option.id),
            details=f"product_id={product_id}, name={option.name}",
        )
    )
    db.delete(option)
    db.commit()
