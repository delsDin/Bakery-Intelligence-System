from datetime import datetime, timezone
from decimal import Decimal
import secrets

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditLog, Order, OrderStatus, Payment, PaymentMethod, PaymentStatus, ShopSettings
from app.modules.payments.schemas import PaymentCreate


def _generate_payment_ref() -> str:
    now = datetime.now(timezone.utc)
    return f"PAY-{now.strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"


def recalculate_order_balance(order: Order) -> None:
    paid = sum(
        (p.amount for p in order.payments if p.status == PaymentStatus.CONFIRMED),
        Decimal("0.00"),
    )
    order.paid_amount = paid.quantize(Decimal("0.01"))
    wallet_used = order.wallet_credit_used or Decimal("0.00")
    order.balance_due = max(
        Decimal("0.00"),
        order.total_amount - wallet_used - order.paid_amount,
    ).quantize(Decimal("0.01"))


def record_payment(db: Session, payload: PaymentCreate, staff_user_id: int) -> Payment:
    order = db.scalar(select(Order).where(Order.id == payload.order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande introuvable")

    if order.status in (OrderStatus.CANCELLED, OrderStatus.REFUSED):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible d'enregistrer un paiement sur une commande annulée ou refusée",
        )

    shop_cfg = db.get(ShopSettings, 1)
    if shop_cfg is not None:
        if payload.method == PaymentMethod.CASH and not shop_cfg.accept_cash:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Le paiement en espèces est actuellement désactivé",
            )
        if payload.method == PaymentMethod.MOBILE_MONEY and not shop_cfg.accept_mobile_money:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Le paiement Mobile Money est actuellement désactivé",
            )

    amount = payload.amount.quantize(Decimal("0.01"))
    if payload.status == PaymentStatus.CONFIRMED and amount > order.balance_due:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Le montant ({amount}) dépasse le solde restant dû ({order.balance_due})",
        )

    payment = Payment(
        reference=_generate_payment_ref(),
        order_id=order.id,
        recorded_by_user_id=staff_user_id,
        amount=amount,
        method=payload.method,
        status=payload.status,
        external_reference=payload.external_reference,
    )
    order.payments.append(payment)
    recalculate_order_balance(order)
    db.flush()

    db.add(
        AuditLog(
            user_id=staff_user_id,
            action="record_payment",
            entity_type="payment",
            entity_id=str(payment.id),
            details=f"order={order.reference}, amount={payment.amount}, status={payment.status.value}",
        )
    )
    db.commit()
    db.refresh(payment)
    return payment


def update_payment_status(
    db: Session,
    payment_id: int,
    new_status: PaymentStatus,
    external_reference: str | None,
    staff_user_id: int,
) -> Payment:
    payment = db.scalar(select(Payment).where(Payment.id == payment_id).with_for_update())
    if payment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paiement introuvable")

    order = db.scalar(select(Order).where(Order.id == payment.order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande associée introuvable")

    if order.status in (OrderStatus.CANCELLED, OrderStatus.REFUSED):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible de modifier un paiement sur une commande annulée ou refusée",
        )

    if new_status == PaymentStatus.CONFIRMED and payment.status != PaymentStatus.CONFIRMED:
        if payment.amount > order.balance_due:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Confirmation impossible : le montant ({payment.amount}) dépasse le solde dû ({order.balance_due})",
            )

    old_status = payment.status
    payment.status = new_status
    if external_reference is not None:
        payment.external_reference = external_reference

    recalculate_order_balance(order)
    db.add(
        AuditLog(
            user_id=staff_user_id,
            action="update_payment_status",
            entity_type="payment",
            entity_id=str(payment.id),
            details=f"{old_status.value} -> {new_status.value}",
        )
    )
    db.commit()
    db.refresh(payment)
    return payment

