"""Routeur REST pour les favoris, avis clients et programme de fidélité.

Permet aux clients de gérer leurs produits favoris, publier des avis soumis à
modération administrateur et consulter leur progression et récompenses fidélité.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, require_permission
from app.core.database import get_db
from app.core.modules import require_module
from app.modules.engagement.permissions import REVIEWS_MODERATE
from app.models import (
    Customer,
    CustomerFavorite,
    LoyaltyReward,
    Order,
    OrderStatus,
    Product,
    ProductReview,
    ShopSettings,
    User,
)
from app.modules.catalog.schemas import ProductPublicOut

router = APIRouter(prefix="/api/engagement", tags=["Engagement et Fidélité"], dependencies=[Depends(require_module("engagement"))])


class ReviewCreate(BaseModel):
    """Données de soumission d'un avis client sur un produit."""

    product_id: int
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=1000)


class ReviewModerate(BaseModel):
    """Décision de modération administrateur d'un avis client."""

    is_approved: bool


class ReviewOut(BaseModel):
    """Représentation d'un avis client."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    customer_id: int
    product_id: int
    rating: int
    comment: str | None
    is_approved: bool
    created_at: datetime


class LoyaltyRewardOut(BaseModel):
    """Représentation d'une récompense de fidélité acquise."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    description: str | None
    is_redeemed: bool
    created_at: datetime


class LoyaltySummaryOut(BaseModel):
    """Synthèse de la progression fidélité du client connecté."""

    completed_orders_count: int
    threshold: int
    orders_until_next_reward: int
    reward_description: str
    rewards: list[LoyaltyRewardOut]


class FavoriteActionOut(BaseModel):
    """Confirmation d'ajout aux favoris."""

    message: str


@router.get("/favorites", response_model=list[ProductPublicOut])
def list_my_favorites(
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Retourne les produits enregistrés en favoris par le client connecté (sans coûts internes)."""
    stmt = (
        select(Product)
        .join(CustomerFavorite, CustomerFavorite.product_id == Product.id)
        .where(CustomerFavorite.customer_id == customer.id, Product.is_active.is_(True))
        .order_by(CustomerFavorite.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    return [ProductPublicOut.from_product(p) for p in db.scalars(stmt).all()]


@router.post("/favorites/{product_id}", response_model=FavoriteActionOut, status_code=status.HTTP_201_CREATED)
def add_favorite(
    product_id: int,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Ajoute un produit aux favoris du client connecté (idempotent)."""
    product = db.get(Product, product_id)
    if product is None or not product.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")

    existing = db.scalar(
        select(CustomerFavorite).where(
            CustomerFavorite.customer_id == customer.id,
            CustomerFavorite.product_id == product_id,
        )
    )
    if existing is None:
        db.add(CustomerFavorite(customer_id=customer.id, product_id=product_id))
        db.commit()
    return {"message": "Produit ajouté aux favoris"}


@router.delete("/favorites/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_favorite(
    product_id: int,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Retire un produit des favoris du client connecté."""
    fav = db.scalar(
        select(CustomerFavorite).where(
            CustomerFavorite.customer_id == customer.id,
            CustomerFavorite.product_id == product_id,
        )
    )
    if fav is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Favori introuvable")
    db.delete(fav)
    db.commit()


@router.post("/reviews", response_model=ReviewOut, status_code=status.HTTP_201_CREATED)
def create_review(
    payload: ReviewCreate,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Soumet un avis client (en attente de modération administrateur)."""
    if db.get(Product, payload.product_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")
    review = ProductReview(
        customer_id=customer.id,
        product_id=payload.product_id,
        rating=payload.rating,
        comment=payload.comment,
        is_approved=False,
    )
    db.add(review)
    db.commit()
    db.refresh(review)
    return review


@router.get("/products/{product_id}/reviews", response_model=list[ReviewOut])
def list_approved_product_reviews(product_id: int, db: Session = Depends(get_db)):
    """Retourne les avis approuvés d'un produit (accès public)."""
    stmt = (
        select(ProductReview)
        .where(ProductReview.product_id == product_id, ProductReview.is_approved.is_(True))
        .order_by(ProductReview.created_at.desc())
    )
    return list(db.scalars(stmt).all())


@router.patch("/reviews/{review_id}/moderate", response_model=ReviewOut)
def moderate_review(
    review_id: int,
    payload: ReviewModerate,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(REVIEWS_MODERATE)),
):
    """Approuve ou masque un avis client depuis le back-office."""
    review = db.get(ProductReview, review_id)
    if review is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Avis introuvable")
    review.is_approved = payload.is_approved
    db.commit()
    db.refresh(review)
    return review


@router.get("/loyalty/me", response_model=LoyaltySummaryOut)
def get_my_loyalty_summary(
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Calcule le solde de fidélité et débloque les récompenses dues selon le seuil configuré."""
    shop_cfg = db.get(ShopSettings, 1)
    threshold = shop_cfg.loyalty_orders_threshold if shop_cfg else 5
    reward_desc = shop_cfg.loyalty_reward_description if shop_cfg else "Un coffret de 6 cupcakes offert"

    completed_count = db.scalar(
        select(func.count(Order.id)).where(
            Order.customer_id == customer.id,
            Order.status == OrderStatus.COMPLETED,
        )
    ) or 0

    existing_rewards = list(
        db.scalars(
            select(LoyaltyReward)
            .where(LoyaltyReward.customer_id == customer.id)
            .order_by(LoyaltyReward.created_at.desc())
        ).all()
    )

    # Déblocage automatique d'une récompense à chaque palier atteint
    earned_total = completed_count // threshold
    if earned_total > len(existing_rewards):
        for idx in range(len(existing_rewards) + 1, earned_total + 1):
            reward = LoyaltyReward(
                customer_id=customer.id,
                title=f"Récompense fidélité palier {idx}",
                description=reward_desc,
                is_redeemed=False,
            )
            db.add(reward)
            existing_rewards.insert(0, reward)
        db.commit()
        for r in existing_rewards:
            db.refresh(r)

    remainder = completed_count % threshold
    until_next = threshold - remainder if remainder > 0 or completed_count == 0 else threshold

    return LoyaltySummaryOut(
        completed_orders_count=completed_count,
        threshold=threshold,
        orders_until_next_reward=until_next,
        reward_description=reward_desc,
        rewards=[LoyaltyRewardOut.model_validate(r) for r in existing_rewards],
    )

