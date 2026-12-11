"""Service métier de gestion des commandes multicanales.

Ce module gère la création de commandes avec historisation des prix et coûts,
le calcul des promotions ciblées, la tarification par zone de livraison, la
machine à états des statuts et le déstockage optionnel des ingrédients en
production.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import secrets

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.modules import module_registry
from app.core.security import normalize_phone
from app.models import (
    AuditLog,
    BehaviorEventType,
    Customer,
    Delivery,
    DeliveryStatus,
    DeliveryZone,
    DiscountType,
    Ingredient,
    Order,
    OrderChannel,
    OrderItem,
    OrderStatus,
    PaymentStatus,
    Product,
    ProductOption,
    Promotion,
    ReceptionMode,
    ShopSettings,
    StockMovement,
    StockMovementType,
    UserBehaviorEvent,
)
from app.modules.orders.schemas import GuestOrderCreate, OrderCreate, OrderQuoteUpdate
from app.modules.customers import notification_service
from app.modules.deliveries import service as tracking_service
from app.modules.referrals import service as referral_service

# Machine à états stricte du cycle de vie d'une commande (section 3.3)
ALLOWED_STATUS_TRANSITIONS: dict[OrderStatus, set[OrderStatus]] = {
    OrderStatus.NEW: {OrderStatus.CONFIRMED, OrderStatus.CANCELLED, OrderStatus.REFUSED},
    OrderStatus.CONFIRMED: {OrderStatus.PENDING_PRODUCTION, OrderStatus.IN_PREPARATION, OrderStatus.CANCELLED},
    OrderStatus.PENDING_PRODUCTION: {OrderStatus.IN_PREPARATION, OrderStatus.CANCELLED},
    OrderStatus.IN_PREPARATION: {OrderStatus.READY, OrderStatus.CANCELLED},
    OrderStatus.READY: {OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP, OrderStatus.DELIVERED_OR_PICKED_UP},
    OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP: {OrderStatus.DELIVERED_OR_PICKED_UP},
    OrderStatus.DELIVERED_OR_PICKED_UP: {OrderStatus.COMPLETED},
    OrderStatus.COMPLETED: set(),
    OrderStatus.CANCELLED: set(),
    OrderStatus.REFUSED: set(),
}

_FULL_TRANSITION_ROLES: frozenset[str] = frozenset({"admin", "commercial"})
_PRODUCTION_ALLOWED_TARGET_STATUSES: frozenset[OrderStatus] = frozenset(
    {
        OrderStatus.PENDING_PRODUCTION,
        OrderStatus.IN_PREPARATION,
        OrderStatus.READY,
    }
)


def compute_product_production_cost(product: Product) -> tuple[Decimal, Decimal, Decimal]:
    """Calcule le coût unitaire des ingrédients, de l'emballage et le coût total."""
    ingredients_cost = Decimal("0.00")
    if product.recipe and product.recipe.yield_quantity > 0:
        batch_cost = sum(
            (item.quantity * item.ingredient.unit_cost for item in product.recipe.items),
            Decimal("0.00"),
        )
        ingredients_cost = (batch_cost / Decimal(product.recipe.yield_quantity)).quantize(Decimal("0.01"))
    packaging_cost = product.packaging_cost
    total_cost = (ingredients_cost + packaging_cost).quantize(Decimal("0.01"))
    return ingredients_cost, packaging_cost, total_cost


def _generate_order_ref() -> str:
    """Génère une référence unique horodatée pour une nouvelle commande."""
    now = datetime.now(timezone.utc)
    return f"CMD-{now.strftime('%Y%m%d')}-{secrets.token_hex(4).upper()}"


def _ensure_aware(dt: datetime) -> datetime:
    """Normalise une date naïve en UTC si nécessaire."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _parse_shop_closures(shop_cfg: ShopSettings) -> tuple[set[int], set[date]]:
    """Extrait les jours de fermeture hebdomadaires (0..6) et dates exceptionnelles configurés."""
    closed_weekdays: set[int] = set()
    if shop_cfg.closed_weekdays:
        for token in shop_cfg.closed_weekdays.split(","):
            raw = token.strip()
            if raw.isdigit():
                val = int(raw)
                if 0 <= val <= 6:
                    closed_weekdays.add(val)
    closed_dates: set[date] = set()
    if shop_cfg.closed_dates:
        for token in shop_cfg.closed_dates.split(","):
            raw = token.strip()
            if not raw:
                continue
            try:
                closed_dates.add(date.fromisoformat(raw))
            except ValueError:
                continue
    return closed_weekdays, closed_dates


def create_order(
    db: Session,
    payload: OrderCreate,
    customer_id: int,
    created_by_user_id: int | None,
    *,
    is_guest_order: bool = False,
    require_delivery_zone_if_configured: bool = False,
    link_anonymous_session: bool = True,
) -> Order:
    """Crée une commande complète en validant produits, options, promo/lien promo et livraison."""
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client introuvable")
    if not customer.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ce compte client est désactivé",
        )

    if payload.reception_mode == ReceptionMode.DELIVERY:
        if not module_registry.is_enabled("deliveries"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Le module livraisons est actuellement désactivé",
            )
        if payload.delivery is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Les informations de livraison sont obligatoires pour le mode livraison",
            )

    if (payload.promotion_code or payload.promotion_link_token) and not module_registry.is_enabled("promotions"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Le module promotions est actuellement désactivé",
        )

    if payload.use_wallet_credit and not is_guest_order and not module_registry.is_enabled("referrals"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Le module parrainage et portefeuille est actuellement désactivé",
        )

    order_items: list[OrderItem] = []
    subtotal = Decimal("0.00")
    max_product_prep_hours = 0

    for item_in in payload.items:
        if item_in.product_id is None:
            custom_name = (item_in.custom_product_name or "").strip()
            if not custom_name:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Un produit sur mesure doit préciser un nom ou une description (custom_product_name)",
                )
            order_items.append(
                OrderItem(
                    product_id=None,
                    product_name=custom_name[:160],
                    quantity=item_in.quantity,
                    unit_price=Decimal("0.00"),
                    unit_cost_snapshot=Decimal("0.00"),
                    options_summary=(item_in.custom_specifications or "").strip() or "Commande sur mesure (prix sur devis)",
                    custom_message=item_in.custom_message,
                    reference_image_url=(item_in.reference_image_url or "").strip()[:500] or None,
                    line_total=Decimal("0.00"),
                )
            )
            continue

        product = db.get(Product, item_in.product_id)
        if (
            product is None
            or not product.is_active
            or not product.is_available
            or product.category is None
            or not product.category.is_active
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Produit {item_in.product_id} indisponible ou introuvable",
            )
        max_product_prep_hours = max(max_product_prep_hours, product.min_prep_hours)

        unit_price = product.base_price
        options_labels: list[str] = []
        if item_in.option_ids:
            options = list(
                db.scalars(
                    select(ProductOption).where(
                        ProductOption.id.in_(item_in.option_ids),
                        ProductOption.product_id == product.id,
                        ProductOption.is_active.is_(True),
                    )
                ).all()
            )
            if len(options) != len(set(item_in.option_ids)):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Une ou plusieurs options de personnalisation sont invalides",
                )
            seen_option_types: set[str] = set()
            for opt in options:
                norm_opt_type = (opt.option_type or "").strip().lower()
                if norm_opt_type and norm_opt_type in seen_option_types:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Impossible de sélectionner plusieurs options de même type ({opt.option_type})",
                    )
                if norm_opt_type:
                    seen_option_types.add(norm_opt_type)
                unit_price += opt.price_delta
                options_labels.append(f"{opt.option_type}: {opt.name}")

        _, _, unit_cost = compute_product_production_cost(product)
        line_total = (unit_price * Decimal(item_in.quantity)).quantize(Decimal("0.01"))
        subtotal += line_total

        order_items.append(
            OrderItem(
                product_id=product.id,
                product_name=product.name,
                quantity=item_in.quantity,
                unit_price=unit_price.quantize(Decimal("0.01")),
                unit_cost_snapshot=unit_cost,
                options_summary=", ".join(options_labels) if options_labels else None,
                custom_message=item_in.custom_message,
                reference_image_url=(item_in.reference_image_url or "").strip()[:500] or None,
                line_total=line_total,
            )
        )

    # Vérification de la date souhaitée : interdiction du passé, jours de fermeture et délai minimum
    if payload.requested_datetime is not None:
        requested_aware = _ensure_aware(payload.requested_datetime)
        now_utc = datetime.now(timezone.utc)
        if requested_aware < now_utc - timedelta(minutes=5):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="La date souhaitée ne peut pas être dans le passé",
            )
        shop_cfg = db.get(ShopSettings, 1)
        if shop_cfg is not None:
            closed_weekdays, closed_dates = _parse_shop_closures(shop_cfg)
            target_day = requested_aware.date()
            if target_day.weekday() in closed_weekdays or target_day in closed_dates:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="L'atelier est fermé à la date souhaitée",
                )
        enforce_delay = (
            (bool(shop_cfg.whatsapp_enforce_min_delay) if shop_cfg is not None else False)
            if payload.channel in (OrderChannel.WHATSAPP, OrderChannel.ATELIER)
            else True
        )
        if enforce_delay:
            shop_min_hours = shop_cfg.min_order_hours if shop_cfg else 0
            required_hours = max(max_product_prep_hours, shop_min_hours)
            earliest_allowed = now_utc + timedelta(hours=required_hours)
            if requested_aware < earliest_allowed:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Délai minimum de préparation non respecté ({required_hours} heures requises)",
                )

    discount_amount = Decimal("0.00")
    promotion_id: int | None = None
    if payload.promotion_code or payload.promotion_link_token:
        if payload.promotion_code:
            cleaned_code = payload.promotion_code.strip().upper()
            promo = db.scalar(
                select(Promotion).where(func.upper(Promotion.code) == cleaned_code).with_for_update()
            )
        else:
            token = (payload.promotion_link_token or "").strip()
            promo = db.scalar(
                select(Promotion)
                .where(or_(Promotion.share_token == token, func.upper(Promotion.code) == token.upper()))
                .with_for_update()
            )
        now = datetime.now(timezone.utc)
        if promo is None or not promo.is_active:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Code ou lien promotionnel invalide")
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
        if subtotal < promo.min_order_amount:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Montant minimum requis : {promo.min_order_amount}",
            )

        if promo.products:
            eligible_product_ids = {pp.product_id for pp in promo.products}
            eligible_subtotal = sum(
                (item.line_total for item in order_items if item.product_id in eligible_product_ids),
                Decimal("0.00"),
            )
            if eligible_subtotal <= Decimal("0.00"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cette promotion ne s'applique à aucun produit de votre commande",
                )
        else:
            eligible_subtotal = subtotal
            if eligible_subtotal <= Decimal("0.00"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cette promotion ne peut pas s'appliquer à une commande sans montant éligible",
                )

        if promo.discount_type == DiscountType.PERCENTAGE:
            raw_discount = (eligible_subtotal * promo.discount_value / Decimal("100")).quantize(
                Decimal("0.01")
            )
            discount_amount = min(eligible_subtotal, max(Decimal("0.00"), raw_discount))
        else:
            discount_amount = min(eligible_subtotal, promo.discount_value).quantize(Decimal("0.01"))

        promo.current_uses += 1
        promotion_id = promo.id

    # Résolution automatique du tarif de livraison si une zone tarifaire est sélectionnée
    delivery_fee = Decimal("0.00")
    resolved_zone_id: int | None = None
    resolved_zone_name: str | None = None

    if payload.reception_mode == ReceptionMode.DELIVERY and payload.delivery is not None:
        if payload.delivery.zone_id is not None:
            zone_obj = db.get(DeliveryZone, payload.delivery.zone_id)
            if zone_obj is None or not zone_obj.is_active:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Zone de livraison introuvable ou inactive",
                )
            resolved_zone_id = zone_obj.id
            resolved_zone_name = zone_obj.name
            delivery_fee = zone_obj.fee
        else:
            if require_delivery_zone_if_configured:
                has_active_zone = (
                    db.scalar(select(DeliveryZone.id).where(DeliveryZone.is_active.is_(True)).limit(1))
                    is not None
                )
                if has_active_zone:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Veuillez sélectionner une zone de livraison valide",
                    )
            resolved_zone_name = payload.delivery.zone
            delivery_fee = payload.delivery.fee

    total_amount = (subtotal - discount_amount + delivery_fee).quantize(Decimal("0.01"))

    guest_token = secrets.token_urlsafe(24) if is_guest_order else None

    order: Order | None = None
    for _ in range(5):
        candidate = Order(
            reference=_generate_order_ref(),
            customer_id=customer_id,
            created_by_user_id=created_by_user_id,
            promotion_id=promotion_id,
            channel=payload.channel,
            status=OrderStatus.NEW,
            reception_mode=payload.reception_mode,
            requested_datetime=payload.requested_datetime,
            requested_slot=payload.requested_slot,
            special_instructions=payload.special_instructions,
            is_guest_order=is_guest_order,
            guest_access_token=guest_token,
            subtotal_amount=subtotal,
            discount_amount=discount_amount,
            delivery_fee=delivery_fee,
            total_amount=total_amount,
            paid_amount=Decimal("0.00"),
            balance_due=total_amount,
            items=order_items,
        )
        if payload.reception_mode == ReceptionMode.DELIVERY and payload.delivery is not None:
            safe_zone_label = resolved_zone_name[:100] if resolved_zone_name else None
            candidate.delivery = Delivery(
                zone_id=resolved_zone_id,
                recipient_name=payload.delivery.recipient_name,
                recipient_phone=payload.delivery.recipient_phone,
                address=payload.delivery.address,
                zone=safe_zone_label,
                destination_latitude=payload.delivery.destination_latitude,
                destination_longitude=payload.delivery.destination_longitude,
                instructions=payload.delivery.instructions,
                fee=delivery_fee,
                scheduled_at=payload.delivery.scheduled_at,
                delivery_pin=tracking_service.generate_delivery_pin(),
            )
        try:
            with db.begin_nested():
                db.add(candidate)
                db.flush()
            order = candidate
            break
        except IntegrityError:
            continue

    if order is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Impossible de générer une référence unique pour la commande, veuillez réessayer",
        )

    # Déduction optionnelle du crédit portefeuille interne (interdite en mode invité)
    if payload.use_wallet_credit and not is_guest_order:
        wallet_used = referral_service.debit_wallet_for_order(
            db=db,
            customer_id=customer_id,
            max_applicable_amount=order.total_amount,
            order=order,
        )
        if wallet_used > Decimal("0.00"):
            order.wallet_credit_used = wallet_used
            order.balance_due = max(Decimal("0.00"), order.total_amount - wallet_used).quantize(Decimal("0.01"))

    if module_registry.is_enabled("tracking") and payload.session_id and payload.session_id.strip():
        cleaned_session = payload.session_id.strip()
        if link_anonymous_session:
            db.execute(
                update(UserBehaviorEvent)
                .where(
                    UserBehaviorEvent.session_id == cleaned_session,
                    UserBehaviorEvent.customer_id.is_(None),
                )
                .values(customer_id=customer_id)
            )
        db.add(
            UserBehaviorEvent(
                session_id=cleaned_session,
                customer_id=customer_id,
                event_type=BehaviorEventType.ORDER_COMPLETED,
                promotion_id=promotion_id,
                page_path="/checkout",
                metadata_json=json.dumps({"order_reference": order.reference}),
            )
        )

    db.add(
        AuditLog(
            user_id=created_by_user_id,
            action="create_guest_order" if is_guest_order else "create_order",
            entity_type="order",
            entity_id=str(order.id),
            details=f"channel={order.channel.value}, guest={is_guest_order}, total={order.total_amount}, wallet={order.wallet_credit_used}",
        )
    )
    notification_service.notify_order_created(db, order)
    db.commit()
    db.refresh(order)
    return order


def create_guest_order(db: Session, payload: GuestOrderCreate) -> Order:
    """Crée une commande web sans compte utilisateur et rattache ou crée une fiche client CRM."""
    normalized_phone = normalize_phone(payload.guest_phone)
    customer = db.scalar(select(Customer).where(Customer.phone == normalized_phone))
    is_new_guest_customer = customer is None
    if customer is not None:
        if not customer.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Ce compte client est désactivé",
            )
        if customer.password_hash is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Un compte client existe déjà pour ce numéro. Veuillez vous connecter pour commander.",
            )
    if customer is None:
        guest_email = str(payload.guest_email).strip().lower() if payload.guest_email else None
        if guest_email and db.scalar(select(Customer).where(func.lower(Customer.email) == guest_email)) is not None:
            guest_email = None
        new_customer = Customer(
            first_name=payload.guest_first_name.strip(),
            last_name=payload.guest_last_name.strip(),
            phone=normalized_phone,
            email=guest_email,
            password_hash=None,
            is_active=True,
        )
        try:
            with db.begin_nested():
                db.add(new_customer)
                db.flush()
            customer = new_customer
        except IntegrityError:
            customer = db.scalar(select(Customer).where(Customer.phone == normalized_phone))
            is_new_guest_customer = False
            if customer is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Conflit lors de la création de la fiche client invité, veuillez réessayer",
                )
            if not customer.is_active:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Ce compte client est désactivé",
                )
            if customer.password_hash is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Un compte client existe déjà pour ce numéro. Veuillez vous connecter pour commander.",
                )

    order_payload = OrderCreate(
        customer_id=customer.id,
        channel=OrderChannel.WEB,
        reception_mode=payload.reception_mode,
        requested_datetime=payload.requested_datetime,
        requested_slot=payload.requested_slot,
        special_instructions=payload.special_instructions,
        promotion_code=payload.promotion_code,
        promotion_link_token=payload.promotion_link_token,
        session_id=payload.session_id,
        use_wallet_credit=False,
        items=payload.items,
        delivery=payload.delivery,
    )
    return create_order(
        db=db,
        payload=order_payload,
        customer_id=customer.id,
        created_by_user_id=None,
        is_guest_order=True,
        require_delivery_zone_if_configured=True,
        link_anonymous_session=is_new_guest_customer,
    )


def quote_custom_order_items(
    db: Session,
    order_id: int,
    payload: OrderQuoteUpdate,
    staff_user_id: int,
) -> Order:
    """Chiffre les lignes sur mesure d'une commande et recalcule sous-total, remise et solde."""
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande introuvable")
    if order.status not in (OrderStatus.NEW, OrderStatus.CONFIRMED):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Le devis ne peut être modifié que tant que la commande est nouvelle ou confirmée",
        )

    items_by_id = {item.id: item for item in order.items}
    seen_ids: set[int] = set()
    staged_updates: list[tuple[OrderItem, Decimal, Decimal, Decimal | None, str | None]] = []
    projected_totals: dict[int, Decimal] = {item.id: item.line_total for item in order.items}

    for entry in payload.items:
        if entry.order_item_id in seen_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Ligne de commande dupliquée dans le devis ({entry.order_item_id})",
            )
        seen_ids.add(entry.order_item_id)
        item = items_by_id.get(entry.order_item_id)
        if item is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Ligne de commande {entry.order_item_id} introuvable sur cette commande",
            )
        if item.product_id is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"La ligne {entry.order_item_id} correspond à un produit catalogue et ne peut pas être chiffrée sur devis",
            )
        unit_price = entry.unit_price.quantize(Decimal("0.01"))
        line_total = (unit_price * Decimal(item.quantity)).quantize(Decimal("0.01"))
        projected_totals[item.id] = line_total
        staged_updates.append(
            (
                item,
                unit_price,
                line_total,
                entry.unit_cost_snapshot.quantize(Decimal("0.01")) if entry.unit_cost_snapshot is not None else None,
                entry.options_summary,
            )
        )

    new_subtotal = sum(projected_totals.values(), Decimal("0.00")).quantize(Decimal("0.01"))
    new_discount = order.discount_amount

    if order.promotion_id is not None:
        promo = db.get(Promotion, order.promotion_id)
        if promo is not None and not promo.products:
            if new_subtotal < promo.min_order_amount:
                new_discount = Decimal("0.00")
            elif promo.discount_type == DiscountType.PERCENTAGE:
                raw_disc = (new_subtotal * promo.discount_value / Decimal("100")).quantize(Decimal("0.01"))
                new_discount = min(new_subtotal, max(Decimal("0.00"), raw_disc))
            else:
                new_discount = min(new_subtotal, promo.discount_value).quantize(Decimal("0.01"))

    new_total = max(
        Decimal("0.00"),
        new_subtotal - new_discount + order.delivery_fee,
    ).quantize(Decimal("0.01"))
    wallet_used = order.wallet_credit_used or Decimal("0.00")
    paid_amount = order.paid_amount or Decimal("0.00")
    if new_total < (paid_amount + wallet_used):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Le nouveau total est inférieur au montant déjà encaissé ou débité du portefeuille",
        )

    for item, unit_price, line_total, unit_cost, opt_summary in staged_updates:
        item.unit_price = unit_price
        item.line_total = line_total
        if unit_cost is not None:
            item.unit_cost_snapshot = unit_cost
        if opt_summary is not None:
            item.options_summary = opt_summary

    order.subtotal_amount = new_subtotal
    order.discount_amount = new_discount
    order.total_amount = new_total
    order.balance_due = max(
        Decimal("0.00"),
        new_total - wallet_used - paid_amount,
    ).quantize(Decimal("0.01"))

    db.add(
        AuditLog(
            user_id=staff_user_id,
            action="quote_custom_order",
            entity_type="order",
            entity_id=str(order.id),
            details=f"subtotal={order.subtotal_amount}, total={order.total_amount}, balance_due={order.balance_due}",
        )
    )
    db.commit()
    db.refresh(order)
    return order


def cancel_customer_order(db: Session, order_id: int, customer_id: int) -> Order:
    """Permet au client propriétaire d'annuler sa commande tant qu'elle n'est ni payée ni en production."""
    order = db.scalar(
        select(Order).where(Order.id == order_id, Order.customer_id == customer_id).with_for_update()
    )
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande introuvable")
    if order.status not in (OrderStatus.NEW, OrderStatus.CONFIRMED):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cette commande ne peut plus être annulée directement, veuillez contacter l'atelier",
        )
    if (order.paid_amount or Decimal("0.00")) > Decimal("0.00"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Une commande déjà payée ne peut pas être annulée en ligne, veuillez contacter l'atelier pour le remboursement",
        )
    return transition_order_status(
        db=db,
        order_id=order.id,
        new_status=OrderStatus.CANCELLED,
        staff_user_id=None,
    )


def _deduct_order_recipe_ingredients(db: Session, order: Order, staff_user_id: int | None) -> None:
    """Déduit atomiquement les ingrédients des recettes d'une commande mise en production."""
    already_deducted = (
        db.scalar(
            select(StockMovement.id)
            .where(
                StockMovement.movement_type == StockMovementType.OUT,
                or_(
                    StockMovement.order_id == order.id,
                    StockMovement.reason == f"Production commande {order.reference}",
                ),
            )
            .limit(1)
        )
        is not None
    )
    if already_deducted:
        return

    required_by_ingredient: dict[int, Decimal] = defaultdict(lambda: Decimal("0.000"))
    product_ids = {item.product_id for item in order.items if item.product_id is not None}
    products_by_id: dict[int, Product] = (
        {
            prod.id: prod
            for prod in db.scalars(select(Product).where(Product.id.in_(product_ids))).all()
        }
        if product_ids
        else {}
    )

    for item in order.items:
        if item.product_id is None:
            continue
        product = products_by_id.get(item.product_id)
        if product is None or product.recipe is None or product.recipe.yield_quantity <= 0:
            continue
        factor = Decimal(item.quantity) / Decimal(product.recipe.yield_quantity)
        for recipe_item in product.recipe.items:
            qty = (recipe_item.quantity * factor).quantize(Decimal("0.001"))
            if qty > Decimal("0.000"):
                required_by_ingredient[recipe_item.ingredient_id] += qty

    for ing_id, required_qty in required_by_ingredient.items():
        ingredient = db.scalar(
            select(Ingredient).where(Ingredient.id == ing_id).with_for_update()
        )
        if ingredient is None:
            continue
        if ingredient.current_stock < required_qty:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Stock insuffisant pour {ingredient.name} "
                    f"(requis : {required_qty} {ingredient.unit}, disponible : {ingredient.current_stock})"
                ),
            )
        ingredient.current_stock -= required_qty
        db.add(
            StockMovement(
                ingredient_id=ingredient.id,
                user_id=staff_user_id,
                order_id=order.id,
                movement_type=StockMovementType.OUT,
                quantity=required_qty,
                reason=f"Production commande {order.reference}",
            )
        )


def _handle_order_cancellation_side_effects(
    db: Session,
    order: Order,
    old_status: OrderStatus,
    staff_user_id: int | None,
    restock_on_cancel: bool = False,
) -> None:
    """Applique les effets de bord cohérents lors d'une annulation ou d'un refus de commande."""
    referral_service.refund_wallet_for_cancelled_order(db, order)

    # Restitution du quota promotionnel afin de ne pas perdre un coupon utilisé sur une commande annulée
    if order.promotion_id is not None:
        promo = db.scalar(select(Promotion).where(Promotion.id == order.promotion_id).with_for_update())
        if promo is not None and promo.current_uses > 0:
            promo.current_uses -= 1

    # Passage des paiements confirmés en remboursé et annulation des paiements en attente
    refunded_total = Decimal("0.00")
    for pay in order.payments:
        if pay.status == PaymentStatus.CONFIRMED:
            pay.status = PaymentStatus.REFUNDED
            refunded_total += pay.amount
        elif pay.status == PaymentStatus.PENDING:
            pay.status = PaymentStatus.CANCELLED

    if refunded_total > Decimal("0.00"):
        db.add(
            AuditLog(
                user_id=staff_user_id,
                action="refund_payments_on_order_cancel",
                entity_type="order",
                entity_id=str(order.id),
                details=f"order={order.reference}, refunded={refunded_total.quantize(Decimal('0.01'))}",
            )
        )
    order.paid_amount = Decimal("0.00")
    order.balance_due = Decimal("0.00")

    # Clôture en échec de la livraison associée afin d'éviter toute tournée orpheline
    if order.delivery is not None and order.delivery.status != DeliveryStatus.DELIVERED:
        order.delivery.status = DeliveryStatus.FAILED

    # Réintégration optionnelle des matières premières si la commande avait déjà été déstockée
    if (
        restock_on_cancel
        and old_status == OrderStatus.IN_PREPARATION
        and module_registry.is_enabled("production_inventory")
    ):
        restock_reason = f"Réintégration annulation {order.reference}"
        already_restocked = (
            db.scalar(
                select(StockMovement.id)
                .where(
                    StockMovement.movement_type == StockMovementType.ADJUSTMENT,
                    or_(
                        StockMovement.order_id == order.id,
                        StockMovement.reason == restock_reason,
                    ),
                )
                .limit(1)
            )
            is not None
        )
        if not already_restocked:
            deduction_reason = f"Production commande {order.reference}"
            out_movements = list(
                db.scalars(
                    select(StockMovement).where(
                        StockMovement.movement_type == StockMovementType.OUT,
                        or_(
                            StockMovement.order_id == order.id,
                            StockMovement.reason == deduction_reason,
                        ),
                    )
                ).all()
            )
            for mv in out_movements:
                ingredient = db.scalar(
                    select(Ingredient).where(Ingredient.id == mv.ingredient_id).with_for_update()
                )
                if ingredient is None:
                    continue
                ingredient.current_stock += mv.quantity
                db.add(
                    StockMovement(
                        ingredient_id=ingredient.id,
                        user_id=staff_user_id,
                        order_id=order.id,
                        movement_type=StockMovementType.ADJUSTMENT,
                        quantity=mv.quantity,
                        reason=restock_reason,
                    )
                )


def transition_order_status(
    db: Session,
    order_id: int,
    new_status: OrderStatus,
    staff_user_id: int | None,
    auto_deduct_stock: bool = False,
    restock_on_cancel: bool = False,
    staff_role_codes: set[str] | frozenset[str] | None = None,
    *,
    commit: bool = True,
    allow_delivery_direct_complete: bool = False,
) -> Order:
    """Fait évoluer le statut d'une commande selon la machine à états et gère stock, promo et paiements."""
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande introuvable")

    if new_status == order.status:
        return order

    if staff_role_codes is not None and not (staff_role_codes & _FULL_TRANSITION_ROLES):
        if new_status not in _PRODUCTION_ALLOWED_TARGET_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Votre rôle ne permet d'effectuer que les transitions d'atelier",
            )

    allowed = ALLOWED_STATUS_TRANSITIONS.get(order.status, set())
    if new_status not in allowed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Transition de statut interdite : {order.status.value} vers {new_status.value}",
        )

    if (
        not allow_delivery_direct_complete
        and order.status == OrderStatus.READY
        and new_status == OrderStatus.DELIVERED_OR_PICKED_UP
        and order.reception_mode == ReceptionMode.DELIVERY
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Une commande en livraison doit passer par le statut en livraison avant d'être marquée livrée",
        )

    if new_status == OrderStatus.COMPLETED and order.balance_due > Decimal("0.00"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible de clôturer une commande tant que le solde restant dû n'est pas réglé",
        )

    if auto_deduct_stock and new_status == OrderStatus.IN_PREPARATION:
        if not module_registry.is_enabled("production_inventory"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Le module production et stocks est actuellement désactivé",
            )
        _deduct_order_recipe_ingredients(db, order, staff_user_id)

    old_status = order.status
    order.status = new_status
    if new_status == OrderStatus.COMPLETED and module_registry.is_enabled("referrals"):
        referral_service.process_referral_reward_on_order_completed(db, order)
    elif new_status in (OrderStatus.CANCELLED, OrderStatus.REFUSED):
        _handle_order_cancellation_side_effects(
            db=db,
            order=order,
            old_status=old_status,
            staff_user_id=staff_user_id,
            restock_on_cancel=restock_on_cancel,
        )

    db.add(
        AuditLog(
            user_id=staff_user_id,
            action="update_order_status",
            entity_type="order",
            entity_id=str(order.id),
            details=(
                f"{old_status.value} vers {new_status.value} "
                f"(auto_deduct={auto_deduct_stock}, restock={restock_on_cancel})"
            ),
        )
    )
    notification_service.notify_order_status_changed(db, order, new_status)
    if commit:
        db.commit()
        db.refresh(order)
    else:
        db.flush()
    return order
