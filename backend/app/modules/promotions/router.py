"""Endpoints REST du module promotions, coupons et liens partageables."""

from datetime import datetime, timezone
from decimal import Decimal
import secrets

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_optional_customer, require_permission
from app.core.database import get_db
from app.core.modules import module_registry, require_module
from app.core.rate_limit import get_client_ip, promotion_public_rate_limiter
from app.modules.promotions.permissions import PROMOTIONS_MANAGE, PROMOTIONS_STATS
from app.models import (
    AuditLog,
    BehaviorEventType,
    Customer,
    Order,
    OrderStatus,
    Product,
    Promotion,
    PromotionProduct,
    User,
    UserBehaviorEvent,
)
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
    now = datetime.now(timezone.utc)
    base_stmt = select(Promotion).where(
        Promotion.is_public.is_(True),
        Promotion.is_active.is_(True),
        Promotion.start_date <= now,
        Promotion.end_date >= now,
        or_(Promotion.max_uses.is_(None), Promotion.current_uses < Promotion.max_uses),
    )
    total = db.scalar(select(func.count()).select_from(base_stmt.subquery())) or 0
    response.headers["X-Total-Count"] = str(total)
    return list(db.scalars(base_stmt.order_by(Promotion.id.desc()).offset(skip).limit(limit)).all())


@router.get("/admin", response_model=list[PromotionOut])
def list_admin_promotions(
    response: Response,
    active_only: bool = False,
    is_public: bool | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(PROMOTIONS_STATS)),
):
    """Liste complète des campagnes promotionnelles réservée au personnel autorisé."""
    stmt = select(Promotion)
    if active_only:
        now = datetime.now(timezone.utc)
        stmt = stmt.where(
            Promotion.is_active.is_(True),
            Promotion.start_date <= now,
            Promotion.end_date >= now,
        )
    if is_public is not None:
        stmt = stmt.where(Promotion.is_public.is_(is_public))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    response.headers["X-Total-Count"] = str(total)
    return list(db.scalars(stmt.order_by(Promotion.id.desc()).offset(skip).limit(limit)).all())


@router.post("", response_model=PromotionOut, status_code=status.HTTP_201_CREATED)
def create_promotion(
    payload: PromotionCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(PROMOTIONS_MANAGE)),
):
    if payload.code and db.scalar(select(Promotion).where(Promotion.code == payload.code)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce code promo existe déjà")

    share_token = payload.share_token.strip() if payload.share_token else secrets.token_urlsafe(12)
    if db.scalar(select(Promotion).where(Promotion.share_token == share_token)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce lien de promotion existe déjà")

    data = payload.model_dump(exclude={"product_ids", "share_token"})
    promo = Promotion(**data, share_token=share_token)
    for pid in payload.product_ids:
        promo.products.append(PromotionProduct(product_id=pid))
    db.add(promo)
    db.flush()
    db.add(
        AuditLog(
            user_id=admin.id,
            action="create_promotion",
            entity_type="promotion",
            entity_id=str(promo.id),
            details=f"code={promo.code}, value={promo.discount_value}",
        )
    )
    db.commit()
    db.refresh(promo)
    return promo


@router.patch("/{promotion_id}", response_model=PromotionOut)
def update_promotion(
    promotion_id: int,
    payload: PromotionUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(PROMOTIONS_MANAGE)),
):
    promo = db.get(Promotion, promotion_id)
    if promo is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Promotion introuvable")

    data = payload.model_dump(exclude_unset=True, exclude={"product_ids"})
    for field, value in data.items():
        setattr(promo, field, value)

    if promo.end_date <= promo.start_date:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La date de fin doit être postérieure à la date de début",
        )

    if payload.product_ids is not None:
        promo.products.clear()
        for pid in payload.product_ids:
            promo.products.append(PromotionProduct(product_id=pid))

    db.add(
        AuditLog(
            user_id=admin.id,
            action="update_promotion",
            entity_type="promotion",
            entity_id=str(promo.id),
        )
    )
    db.commit()
    db.refresh(promo)
    return promo


@router.get("/{promotion_id}/stats", response_model=PromotionStatsOut)
def get_promotion_stats(
    promotion_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(PROMOTIONS_STATS)),
):
    promo = db.get(Promotion, promotion_id)
    if promo is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Promotion introuvable")

    valid_statuses = [
        s for s in OrderStatus if s not in (OrderStatus.CANCELLED, OrderStatus.REFUSED)
    ]
    orders = list(
        db.scalars(
            select(Order).where(Order.promotion_id == promo.id, Order.status.in_(valid_statuses))
        ).all()
    )

    total_sales = sum((o.total_amount for o in orders), Decimal("0.00"))
    total_discount = sum((o.discount_amount for o in orders), Decimal("0.00"))
    total_production_cost = sum(
        (item.unit_cost_snapshot * Decimal(item.quantity) for o in orders for item in o.items),
        Decimal("0.00"),
    )
    revenue_ex_delivery = sum((o.subtotal_amount - o.discount_amount for o in orders), Decimal("0.00"))
    estimated_margin = revenue_ex_delivery - total_production_cost

    return PromotionStatsOut(
        promotion_id=promo.id,
        name=promo.name,
        code=promo.code,
        orders_count=len(orders),
        total_sales=float(total_sales),
        total_discount_given=float(total_discount),
        estimated_gross_margin=float(estimated_margin),
    )


def _ensure_aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _resolve_active_promotion(
    db: Session,
    *,
    promotion_code: str | None = None,
    promotion_link_token: str | None = None,
) -> Promotion:
    """Résout une promotion active par code coupon ou par jeton de lien partageable."""
    if promotion_code:
        promo = db.scalar(select(Promotion).where(Promotion.code == promotion_code.strip()))
    elif promotion_link_token:
        token = promotion_link_token.strip()
        promo = db.scalar(
            select(Promotion).where(or_(Promotion.share_token == token, Promotion.code == token))
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Un code promotionnel ou un lien de promotion est requis",
        )

    now = datetime.now(timezone.utc)
    if promo is None or not promo.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Promotion introuvable ou inactive")
    if now < _ensure_aware(promo.start_date) or now > _ensure_aware(promo.end_date):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cette promotion est expirée ou non encore active",
        )
    if promo.max_uses is not None and promo.current_uses >= promo.max_uses:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Limite d'utilisation de la promotion atteinte",
        )
    return promo


@router.get("/link/{token_or_code}", response_model=PromotionLinkOut)
def resolve_promotion_link(
    token_or_code: str,
    request: Request,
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

    promo = _resolve_active_promotion(db, promotion_link_token=token_or_code)
    if module_registry.is_enabled("tracking") and session_id and session_id.strip():
        db.add(
            UserBehaviorEvent(
                session_id=session_id.strip(),
                customer_id=customer.id if customer else None,
                event_type=BehaviorEventType.PROMO_LINK_VISIT,
                promotion_id=promo.id,
                page_path=f"/promo/{promo.share_token or promo.code}",
            )
        )
        db.commit()

    return PromotionLinkOut(
        id=promo.id,
        name=promo.name,
        code=promo.code,
        share_token=promo.share_token,
        description=promo.description,
        image_url=promo.image_url,
        discount_type=promo.discount_type,
        discount_value=promo.discount_value,
        min_order_amount=promo.min_order_amount,
        start_date=promo.start_date,
        end_date=promo.end_date,
        eligible_product_ids=promo.eligible_product_ids,
        share_path=f"/promo/{promo.share_token or promo.code}",
    )


@router.post("/validate", response_model=PromotionValidateOut)
def validate_promotion_for_cart(
    payload: PromotionValidateRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """Valide un code promo ou un lien de promotion sur un panier sous limitation de débit."""
    rate_key = f"promo_validate:{get_client_ip(request)}"
    promotion_public_rate_limiter.check(
        rate_key,
        detail="Trop de tentatives de validation promotionnelle. Veuillez patienter.",
    )
    promotion_public_rate_limiter.record_failure(rate_key)

    promo = _resolve_active_promotion(
        db,
        promotion_code=payload.promotion_code,
        promotion_link_token=payload.promotion_link_token,
    )

    subtotal = Decimal("0.00")
    line_totals_by_product: dict[int, Decimal] = {}
    for item in payload.items:
        product = db.get(Product, item.product_id)
        if product is None or not product.is_active or not product.is_available:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Produit {item.product_id} indisponible ou introuvable",
            )
        line_total = (product.base_price * Decimal(item.quantity)).quantize(Decimal("0.01"))
        subtotal += line_total
        line_totals_by_product[product.id] = line_totals_by_product.get(product.id, Decimal("0.00")) + line_total

    if subtotal < promo.min_order_amount:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Montant minimum requis : {promo.min_order_amount}",
        )

    if promo.products:
        eligible_ids = {pp.product_id for pp in promo.products}
        eligible_subtotal = sum(
            (amt for pid, amt in line_totals_by_product.items() if pid in eligible_ids),
            Decimal("0.00"),
        )
        if eligible_subtotal <= Decimal("0.00"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cette promotion ne s'applique à aucun produit du panier",
            )
    else:
        eligible_subtotal = subtotal

    if promo.discount_type.value == "percentage":
        discount = (eligible_subtotal * promo.discount_value / Decimal("100")).quantize(Decimal("0.01"))
    else:
        discount = min(eligible_subtotal, promo.discount_value).quantize(Decimal("0.01"))

    return PromotionValidateOut(
        valid=True,
        promotion_id=promo.id,
        promotion_name=promo.name,
        promotion_code=promo.code,
        share_token=promo.share_token,
        subtotal_amount=subtotal,
        discount_amount=discount,
        total_after_discount=max(Decimal("0.00"), subtotal - discount).quantize(Decimal("0.01")),
    )
