"""Routeur REST du catalogue produits, des catégories, options et recommandations.

Expose la consultation publique des catégories, produits et recommandations
complémentaires ainsi que le CRUD administrateur du catalogue.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.modules.catalog.permissions import CATALOG_MANAGE
from app.core.database import get_db
from app.models import AuditLog, Category, Product, ProductOption, User
from app.modules.catalog.schemas import (
    CategoryCreate,
    CategoryOut,
    CategoryUpdate,
    ProductCreate,
    ProductOptionCreate,
    ProductOptionOut,
    ProductOut,
    ProductUpdate,
)
from app.modules.analytics_ml import ml_service
from app.modules.analytics_ml.schemas import ProductRecommendationOut

router = APIRouter(tags=["Catalogue"])


@router.get("/api/categories", response_model=list[CategoryOut])
def list_categories(
    active_only: bool = True,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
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
    _: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Crée une nouvelle catégorie de produits."""
    if db.scalar(select(Category).where(Category.slug == payload.slug)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce slug de catégorie existe déjà")
    category = Category(**payload.model_dump())
    db.add(category)
    db.commit()
    db.refresh(category)
    return category


@router.patch("/api/categories/{category_id}", response_model=CategoryOut)
def update_category(
    category_id: int,
    payload: CategoryUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Met à jour une catégorie existante."""
    category = db.get(Category, category_id)
    if category is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Catégorie introuvable")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(category, field, value)
    db.commit()
    db.refresh(category)
    return category


@router.get("/api/products", response_model=list[ProductOut])
def list_products(
    category_id: int | None = None,
    featured: bool | None = None,
    is_new: bool | None = None,
    available_only: bool = True,
    q: str | None = None,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
):
    """Liste les produits du catalogue avec filtres et pagination."""
    stmt = select(Product).where(Product.is_active.is_(True))
    if available_only:
        stmt = stmt.where(Product.is_available.is_(True))
    if category_id is not None:
        stmt = stmt.where(Product.category_id == category_id)
    if featured is not None:
        stmt = stmt.where(Product.is_featured.is_(featured))
    if is_new is not None:
        stmt = stmt.where(Product.is_new.is_(is_new))
    if q:
        stmt = stmt.where(Product.name.ilike(f"%{q}%"))
    stmt = stmt.order_by(Product.id.desc()).offset(skip).limit(limit)
    return list(db.scalars(stmt).all())


@router.get("/api/products/{product_id}", response_model=ProductOut)
def get_product(product_id: int, db: Session = Depends(get_db)):
    """Retourne le détail d'un produit actif."""
    product = db.get(Product, product_id)
    if product is None or not product.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")
    return product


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
    if db.get(Category, payload.category_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Catégorie introuvable")
    if db.scalar(select(Product).where(Product.slug == payload.slug)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce slug de produit existe déjà")

    data = payload.model_dump(exclude={"options"})
    product = Product(**data)
    for opt in payload.options:
        product.options.append(ProductOption(**opt.model_dump()))
    db.add(product)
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
    db.refresh(product)
    return product


@router.patch("/api/products/{product_id}", response_model=ProductOut)
def update_product(
    product_id: int,
    payload: ProductUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Met à jour partiellement une fiche produit et journalise les changements."""
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")
    old_price = product.base_price
    updates = payload.model_dump(exclude_unset=True)
    for field, value in updates.items():
        setattr(product, field, value)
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
    return product


@router.post("/api/products/{product_id}/options", response_model=ProductOptionOut, status_code=status.HTTP_201_CREATED)
def add_product_option(
    product_id: int,
    payload: ProductOptionCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CATALOG_MANAGE)),
):
    """Ajoute une option de personnalisation à un produit existant."""
    if db.get(Product, product_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")
    option = ProductOption(product_id=product_id, **payload.model_dump())
    db.add(option)
    db.commit()
    db.refresh(option)
    return option
