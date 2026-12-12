"""Endpoints REST du module promotions, coupons et liens partageables."""

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_optional_customer, require_permission
from app.core.database import get_db
from app.core.modules import require_module
from app.core.rate_limit import get_client_ip, promotion_public_rate_limiter
from app.models import Customer, User
from app.modules.promotions import service as promotion_service
from app.modules.promotions.permissions import PROMOTIONS_MANAGE, PROMOTIONS_STATS
from app.modules.promotions.schemas import (
    PromotionCreate,
    PromotionLinkOut,
    PromotionOut,
    PromotionPublicOut,
    PromotionStatsOut,
    PromotionUpdate,
    PromotionValidateOut,
    PromotionValidateRequest,
)

router = APIRouter(prefix="/api/promotions", tags=["Promotions"], dependencies=[Depends(require_module("promotions"))])


@router.get("", response_model=list[PromotionPublicOut])
def list_public_promotions(
    response: Response,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Liste uniquement les offres promotionnelles publiques, actives et non épuisées."""
    items, total = promotion_service.list_public_promotions(db, skip=skip, limit=limit)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/admin", response_model=list[PromotionOut])
def list_admin_promotions(
    response: Response,
    active_only: bool = False,
    is_public: bool | None = None,
    q: str | None = Query(default=None, max_length=120),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(PROMOTIONS_STATS)),
):
    """Liste complète des campagnes promotionnelles réservée au personnel autorisé."""
    items, total = promotion_service.list_admin_promotions(
        db,
        active_only=active_only,
        is_public=is_public,
        q=q,
        skip=skip,
        limit=limit,
    )
    response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/link/{token_or_code}", response_model=PromotionLinkOut)
def resolve_promotion_link(
    request: Request,
    token_or_code: str = Path(..., min_length=1, max_length=64),
    session_id: str | None = Query(default=None, max_length=100),
    db: Session = Depends(get_db),
    customer: Customer | None = Depends(get_optional_customer),
):
    """Résout un lien de promotion public sous limitation de débit et journalise la visite si le suivi est actif."""
    rate_key = f"promo_link:{get_client_ip(request)}"
    promotion_public_rate_limiter.check(
        rate_key,
        detail="Trop de tentatives de consultation de lien promotionnel. Veuillez patienter.",
    )
    promotion_public_rate_limiter.record_failure(rate_key)
    return promotion_service.resolve_promotion_link_details(
        db,
        token_or_code=token_or_code,
        session_id=session_id,
        customer_id=customer.id if customer else None,
    )


@router.post("/validate", response_model=PromotionValidateOut)
def validate_promotion_for_cart(
    payload: PromotionValidateRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """Valide un code promo ou un lien de promotion sur un panier avec options de personnalisation."""
    rate_key = f"promo_validate:{get_client_ip(request)}"
    promotion_public_rate_limiter.check(
        rate_key,
        detail="Trop de tentatives de validation promotionnelle. Veuillez patienter.",
    )
    promotion_public_rate_limiter.record_failure(rate_key)
    return promotion_service.validate_promotion_for_cart(db, payload)


@router.post("", response_model=PromotionOut, status_code=status.HTTP_201_CREATED)
def create_promotion(
    payload: PromotionCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(PROMOTIONS_MANAGE)),
):
    """Crée une campagne promotionnelle en garantissant l'unicité du code et des cibles produits."""
    return promotion_service.create_promotion(db, payload, admin_user_id=admin.id)


@router.get("/{promotion_id}", response_model=PromotionOut)
def get_promotion_detail(
    promotion_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(PROMOTIONS_STATS)),
):
    """Retourne le détail complet back-office d'une campagne promotionnelle."""
    return promotion_service.get_promotion_or_404(db, promotion_id)


@router.patch("/{promotion_id}", response_model=PromotionOut)
def update_promotion(
    promotion_id: int,
    payload: PromotionUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(PROMOTIONS_MANAGE)),
):
    """Met à jour une campagne promotionnelle en vérifiant la période, le quota et les cibles."""
    return promotion_service.update_promotion(
        db,
        promotion_id,
        payload,
        admin_user_id=admin.id,
    )


@router.delete("/{promotion_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_promotion(
    promotion_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(PROMOTIONS_MANAGE)),
):
    """Supprime une campagne promotionnelle inutilisée et nettoie sa bannière si elle est orpheline."""
    promotion_service.delete_promotion(db, promotion_id, admin_user_id=admin.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{promotion_id}/stats", response_model=PromotionStatsOut)
def get_promotion_stats(
    promotion_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(PROMOTIONS_STATS)),
):
    """Calcule les indicateurs de ventes, remises et marge brute estimée d'une promotion."""
    return promotion_service.get_promotion_stats(db, promotion_id)
