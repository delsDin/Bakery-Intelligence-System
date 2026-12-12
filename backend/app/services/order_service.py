from datetime import datetime, timezone
from decimal import Decimal
import secrets

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AuditLog,
    Customer,
    Delivery,
    DiscountType,
    Order,
    OrderItem,
    OrderStatus,
    Product,
    ProductOption,
    Promotion,
    ReceptionMode,
)
from app.schemas.order import OrderCreate

# Machine à états stricte du cycle de vie d'une commande (§3.3)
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


def compute_product_production_cost(product: Product) -> tuple[Decimal, Decimal, Decimal]:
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
    now = datetime.now(timezone.utc)
    return f"CMD-{now.strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"


def _ensure_aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def create_order(
    db: Session,
    payload: OrderCreate,
    customer_id: int,
    created_by_user_id: int | None,
) -> Order:
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client introuvable")

    if payload.reception_mode == ReceptionMode.DELIVERY and payload.delivery is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Les informations de livraison sont obligatoires pour le mode livraison",
        )

    order_items: list[OrderItem] = []
    subtotal = Decimal("0.00")

    for item_in in payload.items:
        product = db.get(Product, item_in.product_id)
        if product is None or not product.is_active or not product.is_available:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Produit {item_in.product_id} indisponible ou introuvable",
            )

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
            for opt in options:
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
                line_total=line_total,
            )
        )

    discount_amount = Decimal("0.00")
    promotion_id: int | None = None
    if payload.promotion_code:
        # Verrouillage de ligne (with_for_update) pour éviter les race conditions sur max_uses
        promo = db.scalar(
            select(Promotion).where(Promotion.code == payload.promotion_code).with_for_update()
        )
        now = datetime.now(timezone.utc)
        if promo is None or not promo.is_active:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Code promotionnel invalide")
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

        # Vérification du ciblage produit (promotion_products)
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

        if promo.discount_type == DiscountType.PERCENTAGE:
            discount_amount = (eligible_subtotal * promo.discount_value / Decimal("100")).quantize(
                Decimal("0.01")
            )
        else:
            discount_amount = min(eligible_subtotal, promo.discount_value).quantize(Decimal("0.01"))

        promo.current_uses += 1
        promotion_id = promo.id

    delivery_fee = payload.delivery.fee if payload.delivery else Decimal("0.00")
    total_amount = (subtotal - discount_amount + delivery_fee).quantize(Decimal("0.01"))

    order = Order(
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
        subtotal_amount=subtotal,
        discount_amount=discount_amount,
        delivery_fee=delivery_fee,
        total_amount=total_amount,
        paid_amount=Decimal("0.00"),
        balance_due=total_amount,
        items=order_items,
    )

    if payload.reception_mode == ReceptionMode.DELIVERY and payload.delivery is not None:
        order.delivery = Delivery(
            recipient_name=payload.delivery.recipient_name,
            recipient_phone=payload.delivery.recipient_phone,
            address=payload.delivery.address,
            zone=payload.delivery.zone,
            instructions=payload.delivery.instructions,
            fee=payload.delivery.fee,
            scheduled_at=payload.delivery.scheduled_at,
        )

    db.add(order)
    db.flush()
    db.add(
        AuditLog(
            user_id=created_by_user_id,
            action="create_order",
            entity_type="order",
            entity_id=str(order.id),
            details=f"channel={order.channel.value}, total={order.total_amount}",
        )
    )
    db.commit()
    db.refresh(order)
    return order


def transition_order_status(
    db: Session,
    order_id: int,
    new_status: OrderStatus,
    staff_user_id: int,
) -> Order:
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande introuvable")

    if new_status == order.status:
        return order

    allowed = ALLOWED_STATUS_TRANSITIONS.get(order.status, set())
    if new_status not in allowed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Transition de statut interdite : {order.status.value} -> {new_status.value}",
        )

    old_status = order.status
    order.status = new_status
    db.add(
        AuditLog(
            user_id=staff_user_id,
            action="update_order_status",
            entity_type="order",
            entity_id=str(order.id),
            details=f"{old_status.value} -> {new_status.value}",
        )
    )
    db.commit()
    db.refresh(order)
    return order

