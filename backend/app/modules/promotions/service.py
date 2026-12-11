"""Logique métier du module promotions, coupons, liens partageables et statistiques."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
import secrets

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core import storage_service
from app.core.modules import module_registry
from app.models import (
    AuditLog,
    BehaviorEventType,
    DiscountType,
    Order,
    OrderItem,
    OrderStatus,
    Product,
    ProductOption,
    Promotion,
    PromotionProduct,
    UserBehaviorEvent,
)
from app.modules.promotions.schemas import (
    PromotionCreate,
    PromotionLinkOut,
    PromotionStatsOut,
    PromotionUpdate,
    PromotionValidateOut,
    PromotionValidateRequest,
    normalize_utc_datetime,
)

SAFE_PROMOTION_IMAGE_PATTERN = re.compile(r"^[a-f0-9]{16,32}\.webp$")
IMMUTABLE_AFTER_USE_FIELDS = ("code", "share_token", "discount_type", "discount_value")
PROMO_LINK_VISIT_DEDUP_SECONDS = 60


def ensure_aware(dt: datetime) -> datetime:
    """Garantit un horodatage UTC timezone-aware pour les comparaisons de dates."""
    return normalize_utc_datetime(dt)


def _to_money(value: object) -> Decimal:
    """Convertit un résultat d'agrégation SQL numérique en Decimal arrondi au centime."""
    if value is None:
        return Decimal("0.00")
    return Decimal(str(value)).quantize(Decimal("0.01"))


def _escape_like(term: str) -> str:
    """Échappe les jokers SQL LIKE pour une recherche textuelle littérale."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def extract_managed_promotion_image_filename(url: str | None) -> str | None:
    """Retourne le nom WebP uniquement si l'URL cible un fichier géré promotions/<fichier>."""
    if not url:
        return None
    key = storage_service.extract_key_from_url(url)
    if not key or not key.startswith("promotions/"):
        return None
    filename = key[len("promotions/") :]
    if not SAFE_PROMOTION_IMAGE_PATTERN.match(filename):
        return None
    return filename


def cleanup_unreferenced_promotion_image(db: Session, url: str | None) -> bool:
    """Supprime une bannière WebP gérée dans promotions/ si aucune campagne ne la référence plus."""
    filename = extract_managed_promotion_image_filename(url)
    if not filename or not url:
        return False
    still_referenced = db.scalar(select(Promotion.id).where(Promotion.image_url == url).limit(1))
    if still_referenced is not None:
        return False
    return storage_service.delete_object(f"promotions/{filename}", private=False)


def _validate_target_products_exist(db: Session, product_ids: list[int]) -> None:
    """Vérifie en une seule requête que tous les produits ciblés existent en base."""
    if not product_ids:
        return
    existing_ids = set(db.scalars(select(Product.id).where(Product.id.in_(product_ids))).all())
    missing_ids = [pid for pid in product_ids if pid not in existing_ids]
    if missing_ids:
        missing_str = ", ".join(str(pid) for pid in missing_ids)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Produit(s) introuvable(s) pour le ciblage promotionnel : {missing_str}",
        )


def _has_promotion_usage(db: Session, promo: Promotion) -> bool:
    """Indique si la promotion a déjà été utilisée ou liée à au moins une commande."""
    if promo.current_uses > 0:
        return True
    linked_order_id = db.scalar(select(Order.id).where(Order.promotion_id == promo.id).limit(1))
    return linked_order_id is not None


def list_public_promotions(
    db: Session,
    *,
    skip: int = 0,
    limit: int = 50,
) -> tuple[list[Promotion], int]:
    """Retourne les offres publiques actives et non épuisées ainsi que le total correspondant."""
    now = datetime.now(timezone.utc)
    base_stmt = select(Promotion).where(
        Promotion.is_public.is_(True),
        Promotion.is_active.is_(True),
        Promotion.start_date <= now,
        Promotion.end_date >= now,
        or_(Promotion.max_uses.is_(None), Promotion.current_uses < Promotion.max_uses),
    )
    total = int(db.scalar(select(func.count()).select_from(base_stmt.subquery())) or 0)
    items = list(db.scalars(base_stmt.order_by(Promotion.id.desc()).offset(skip).limit(limit)).all())
    return items, total


def list_admin_promotions(
    db: Session,
    *,
    active_only: bool = False,
    is_public: bool | None = None,
    q: str | None = None,
    skip: int = 0,
    limit: int = 50,
) -> tuple[list[Promotion], int]:
    """Retourne la liste back-office filtrée des promotions et le total correspondant."""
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
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip().lower())}%"
        stmt = stmt.where(
            or_(
                func.lower(Promotion.name).like(pattern, escape="\\"),
                func.lower(func.coalesce(Promotion.code, "")).like(pattern, escape="\\"),
                func.lower(func.coalesce(Promotion.description, "")).like(pattern, escape="\\"),
            )
        )
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    items = list(db.scalars(stmt.order_by(Promotion.id.desc()).offset(skip).limit(limit)).all())
    return items, total


def get_promotion_or_404(db: Session, promotion_id: int) -> Promotion:
    """Récupère une promotion par identifiant ou lève une erreur 404."""
    promo = db.get(Promotion, promotion_id)
    if promo is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Promotion introuvable")
    return promo


def _get_promotion_for_update_or_404(db: Session, promotion_id: int) -> Promotion:
    """Verrouille en écriture (FOR UPDATE) une promotion existante ou lève une erreur 404."""
    promo = db.scalar(select(Promotion).where(Promotion.id == promotion_id).with_for_update())
    if promo is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Promotion introuvable")
    return promo


def create_promotion(
    db: Session,
    payload: PromotionCreate,
    *,
    admin_user_id: int,
) -> Promotion:
    """Crée une campagne promotionnelle en validant l'unicité et le ciblage produit."""
    if payload.code:
        existing_code = db.scalar(
            select(Promotion).where(func.lower(Promotion.code) == payload.code.lower())
        )
        if existing_code is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce code promo existe déjà")

    share_token = payload.share_token if payload.share_token else secrets.token_urlsafe(12)
    if db.scalar(select(Promotion).where(Promotion.share_token == share_token)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce lien de promotion existe déjà")

    _validate_target_products_exist(db, payload.product_ids)

    data = payload.model_dump(exclude={"product_ids", "share_token"})
    promo = Promotion(**data, share_token=share_token)
    for pid in payload.product_ids:
        promo.products.append(PromotionProduct(product_id=pid))
    db.add(promo)
    try:
        db.flush()
        db.add(
            AuditLog(
                user_id=admin_user_id,
                action="create_promotion",
                entity_type="promotion",
                entity_id=str(promo.id),
                details=f"code={promo.code}, value={promo.discount_value}",
            )
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflit d'unicité sur le code promo, le lien de partage ou le ciblage produit",
        ) from exc
    db.refresh(promo)
    return promo


def update_promotion(
    db: Session,
    promotion_id: int,
    payload: PromotionUpdate,
    *,
    admin_user_id: int,
) -> Promotion:
    """Met à jour une promotion sous verrou SQL, protège les champs financiers et nettoie la bannière."""
    promo = _get_promotion_for_update_or_404(db, promotion_id)
    old_image_url = promo.image_url

    data = payload.model_dump(exclude_unset=True, exclude={"product_ids"})

    locked_requested = [
        field for field in IMMUTABLE_AFTER_USE_FIELDS if field in data and data[field] != getattr(promo, field)
    ]
    if locked_requested and _has_promotion_usage(db, promo):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Impossible de modifier le code, le lien ou les paramètres de remise "
                "d'une promotion déjà utilisée sur une commande"
            ),
        )

    if "code" in data and data["code"]:
        existing_code = db.scalar(
            select(Promotion).where(
                func.lower(Promotion.code) == str(data["code"]).lower(),
                Promotion.id != promo.id,
            )
        )
        if existing_code is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce code promo existe déjà")

    if "share_token" in data and data["share_token"]:
        existing_token = db.scalar(
            select(Promotion).where(
                Promotion.share_token == data["share_token"],
                Promotion.id != promo.id,
            )
        )
        if existing_token is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce lien de promotion existe déjà")

    for field, value in data.items():
        setattr(promo, field, value)

    if promo.code is None and promo.share_token is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Une promotion doit conserver au moins un code promo ou un lien de partage",
        )

    if promo.discount_type == DiscountType.PERCENTAGE and promo.discount_value > Decimal("100"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Une réduction en pourcentage ne peut pas dépasser 100 %",
        )

    if ensure_aware(promo.end_date) <= ensure_aware(promo.start_date):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La date de fin doit être postérieure à la date de début",
        )

    if promo.max_uses is not None and promo.max_uses < promo.current_uses:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"La limite d'utilisation ({promo.max_uses}) ne peut pas être inférieure "
                f"au nombre d'utilisations actuelles ({promo.current_uses})"
            ),
        )

    if payload.product_ids is not None:
        _validate_target_products_exist(db, payload.product_ids)
        desired_ids = set(payload.product_ids)
        promo.products[:] = [pp for pp in promo.products if pp.product_id in desired_ids]
        existing_target_ids = {pp.product_id for pp in promo.products}
        for pid in payload.product_ids:
            if pid not in existing_target_ids:
                promo.products.append(PromotionProduct(product_id=pid))

    db.add(
        AuditLog(
            user_id=admin_user_id,
            action="update_promotion",
            entity_type="promotion",
            entity_id=str(promo.id),
        )
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflit d'intégrité lors de la mise à jour de la promotion",
        ) from exc

    if old_image_url and old_image_url != promo.image_url:
        cleanup_unreferenced_promotion_image(db, old_image_url)

    db.refresh(promo)
    return promo


def delete_promotion(
    db: Session,
    promotion_id: int,
    *,
    admin_user_id: int,
) -> None:
    """Supprime sous verrou SQL une promotion jamais utilisée et nettoie sa bannière orpheline."""
    promo = _get_promotion_for_update_or_404(db, promotion_id)
    if _has_promotion_usage(db, promo):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Impossible de supprimer une promotion déjà utilisée ou associée à une commande. "
                "Désactivez-la plutôt via is_active=false."
            ),
        )

    old_image_url = promo.image_url
    promo_code = promo.code
    promo_id = promo.id

    db.execute(
        update(UserBehaviorEvent)
        .where(UserBehaviorEvent.promotion_id == promo_id)
        .values(promotion_id=None)
    )
    db.delete(promo)
    db.add(
        AuditLog(
            user_id=admin_user_id,
            action="delete_promotion",
            entity_type="promotion",
            entity_id=str(promo_id),
            details=f"code={promo_code}",
        )
    )
    db.commit()

    if old_image_url:
        cleanup_unreferenced_promotion_image(db, old_image_url)


def get_promotion_stats(db: Session, promotion_id: int) -> PromotionStatsOut:
    """Calcule les statistiques d'une promotion par agrégation SQL directe en Decimal."""
    promo = get_promotion_or_404(db, promotion_id)
    valid_statuses = [
        s for s in OrderStatus if s not in (OrderStatus.CANCELLED, OrderStatus.REFUSED)
    ]

    order_row = db.execute(
        select(
            func.count(Order.id),
            func.coalesce(func.sum(Order.total_amount), Decimal("0.00")),
            func.coalesce(func.sum(Order.discount_amount), Decimal("0.00")),
            func.coalesce(func.sum(Order.subtotal_amount - Order.discount_amount), Decimal("0.00")),
        ).where(Order.promotion_id == promo.id, Order.status.in_(valid_statuses))
    ).one()

    orders_count = int(order_row[0] or 0)
    total_sales = _to_money(order_row[1])
    total_discount = _to_money(order_row[2])
    revenue_ex_delivery = _to_money(order_row[3])

    total_cost_raw = db.scalar(
        select(
            func.coalesce(func.sum(OrderItem.unit_cost_snapshot * OrderItem.quantity), Decimal("0.00"))
        )
        .join(Order, OrderItem.order_id == Order.id)
        .where(Order.promotion_id == promo.id, Order.status.in_(valid_statuses))
    )
    total_production_cost = _to_money(total_cost_raw)
    estimated_margin = (revenue_ex_delivery - total_production_cost).quantize(Decimal("0.01"))

    return PromotionStatsOut(
        promotion_id=promo.id,
        name=promo.name,
        code=promo.code,
        orders_count=orders_count,
        total_sales=total_sales,
        total_discount_given=total_discount,
        estimated_gross_margin=estimated_margin,
    )


def resolve_active_promotion(
    db: Session,
    *,
    promotion_code: str | None = None,
    promotion_link_token: str | None = None,
) -> Promotion:
    """Résout une promotion active par code coupon insensible à la casse ou jeton de partage."""
    cleaned_code = (promotion_code or "").strip()
    cleaned_token = (promotion_link_token or "").strip()

    if cleaned_code:
        promo = db.scalar(
            select(Promotion).where(func.lower(Promotion.code) == cleaned_code.lower())
        )
    elif cleaned_token:
        promo = db.scalar(
            select(Promotion).where(
                or_(
                    Promotion.share_token == cleaned_token,
                    func.lower(Promotion.code) == cleaned_token.lower(),
                )
            )
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Un code promotionnel ou un lien de promotion est requis",
        )

    now = datetime.now(timezone.utc)
    if promo is None or not promo.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Promotion introuvable ou inactive")
    if now < ensure_aware(promo.start_date) or now > ensure_aware(promo.end_date):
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


def resolve_promotion_link_details(
    db: Session,
    *,
    token_or_code: str,
    session_id: str | None = None,
    customer_id: int | None = None,
) -> PromotionLinkOut:
    """Résout un lien promotionnel public et journalise la visite si tracking est actif."""
    promo = resolve_active_promotion(db, promotion_link_token=token_or_code)
    clean_session = (session_id or "").strip()
    if module_registry.is_enabled("tracking") and clean_session:
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=PROMO_LINK_VISIT_DEDUP_SECONDS)
        recent_visit = db.scalar(
            select(UserBehaviorEvent.id)
            .where(
                UserBehaviorEvent.session_id == clean_session,
                UserBehaviorEvent.promotion_id == promo.id,
                UserBehaviorEvent.event_type == BehaviorEventType.PROMO_LINK_VISIT,
                UserBehaviorEvent.created_at >= cutoff,
            )
            .limit(1)
        )
        if recent_visit is None:
            db.add(
                UserBehaviorEvent(
                    session_id=clean_session,
                    customer_id=customer_id,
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


def validate_promotion_for_cart(
    db: Session,
    payload: PromotionValidateRequest,
) -> PromotionValidateOut:
    """Calcule la validité et la remise d'une promotion sur un panier avec options."""
    promo = resolve_active_promotion(
        db,
        promotion_code=payload.promotion_code,
        promotion_link_token=payload.promotion_link_token,
    )

    unique_product_ids = list(dict.fromkeys(item.product_id for item in payload.items))
    products_by_id = {
        p.id: p
        for p in db.scalars(
            select(Product)
            .options(selectinload(Product.category))
            .where(Product.id.in_(unique_product_ids))
        ).all()
    }

    all_option_ids = {oid for item in payload.items for oid in item.option_ids}
    options_by_id: dict[int, ProductOption] = {}
    if all_option_ids:
        options_by_id = {
            opt.id: opt
            for opt in db.scalars(
                select(ProductOption).where(
                    ProductOption.id.in_(all_option_ids),
                    ProductOption.is_active.is_(True),
                )
            ).all()
        }

    subtotal = Decimal("0.00")
    line_totals_by_product: dict[int, Decimal] = {}
    for item in payload.items:
        product = products_by_id.get(item.product_id)
        if (
            product is None
            or not product.is_active
            or not product.is_available
            or product.category is None
            or not product.category.is_active
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Produit {item.product_id} indisponible ou introuvable",
            )

        unit_price = product.base_price
        if item.option_ids:
            matched_options = [
                opt
                for oid in item.option_ids
                if (opt := options_by_id.get(oid)) is not None and opt.product_id == product.id
            ]
            if len(matched_options) != len(item.option_ids):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Une ou plusieurs options de personnalisation sont invalides",
                )
            seen_option_types: set[str] = set()
            for opt in matched_options:
                norm_opt_type = (opt.option_type or "").strip().lower()
                if norm_opt_type and norm_opt_type in seen_option_types:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Impossible de sélectionner plusieurs options de même type ({opt.option_type})",
                    )
                if norm_opt_type:
                    seen_option_types.add(norm_opt_type)
                unit_price += opt.price_delta

        line_total = (unit_price * Decimal(item.quantity)).quantize(Decimal("0.01"))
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
        if eligible_subtotal <= Decimal("0.00"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cette promotion ne peut pas s'appliquer à un panier sans montant éligible",
            )

    if promo.discount_type == DiscountType.PERCENTAGE:
        raw_discount = (eligible_subtotal * promo.discount_value / Decimal("100")).quantize(
            Decimal("0.01")
        )
        discount = min(eligible_subtotal, max(Decimal("0.00"), raw_discount))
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

