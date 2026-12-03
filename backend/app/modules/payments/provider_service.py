"""Service adaptateur Mobile Money (initiation de paiement et webhook signé).

Fournit une abstraction légère pour initier des paiements Mobile Money auprès
d'opérateurs ou d'agrégateurs HTTP (FedaPay, Kkiapay, MTN MoMo, Moov Money,
Wave), vérifier les signatures HMAC SHA-256 en politique fail closed, et
réconcilier les callbacks de manière atomique et idempotente.
"""

from decimal import Decimal
import hashlib
import hmac
import json
import secrets
from typing import Any
from urllib import error as url_error
from urllib import request as url_request

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import (
    AuditLog,
    Customer,
    NotificationChannel,
    Order,
    OrderStatus,
    Payment,
    PaymentMethod,
    PaymentStatus,
    ShopSettings,
)
from app.modules.customers import notification_service
from app.modules.payments.service import _generate_payment_ref, recalculate_order_balance

PROVIDER_STATUS_MAP: dict[str, PaymentStatus] = {
    "succeeded": PaymentStatus.CONFIRMED,
    "approved": PaymentStatus.CONFIRMED,
    "completed": PaymentStatus.CONFIRMED,
    "paid": PaymentStatus.CONFIRMED,
    "failed": PaymentStatus.REJECTED,
    "declined": PaymentStatus.REJECTED,
    "rejected": PaymentStatus.REJECTED,
    "cancelled": PaymentStatus.CANCELLED,
    "canceled": PaymentStatus.CANCELLED,
    "refunded": PaymentStatus.REFUNDED,
}


def get_mobile_money_provider_status() -> dict[str, Any]:
    """Retourne l'état opérationnel de l'adaptateur Mobile Money sans exposer de secrets."""
    configured = bool(settings.MOBILE_MONEY_API_URL and settings.MOBILE_MONEY_API_KEY)
    inactive_mode = "desactive" if settings.is_production else "simule"
    return {
        "enabled": settings.MOBILE_MONEY_ENABLED,
        "configured": configured,
        "provider": settings.MOBILE_MONEY_PROVIDER.lower(),
        "currency": settings.MOBILE_MONEY_CURRENCY,
        "mode": "live" if (settings.MOBILE_MONEY_ENABLED and configured) else inactive_mode,
    }


def verify_webhook_signature(raw_body: bytes, signature_header: str | None) -> bool:
    """Vérifie la signature HMAC SHA-256 (sha256=<hex>) transmise par l'agrégateur.

    Politique fail closed en production ou lorsque MOBILE_MONEY_ENABLED=true.
    """
    secret = settings.MOBILE_MONEY_WEBHOOK_SECRET
    if not secret:
        if settings.ENVIRONMENT.lower() == "production" or settings.MOBILE_MONEY_ENABLED:
            return False
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def call_provider_initiate(
    *,
    payment_reference: str,
    amount: Decimal,
    phone_number: str,
    order_reference: str,
    idempotency_key: str,
) -> tuple[bool, str | None, str | None, str | None]:
    """Appelle l'API HTTP de l'opérateur/agrégateur pour initier un paiement Mobile Money.

    Retourne (succes, provider_transaction_id, checkout_url, error_detail).
    """
    if not (settings.MOBILE_MONEY_ENABLED and settings.MOBILE_MONEY_API_URL and settings.MOBILE_MONEY_API_KEY):
        if settings.is_production:
            return (
                False,
                None,
                None,
                "Service Mobile Money non activé ou incomplètement configuré en production",
            )
        sim_tx = idempotency_key if idempotency_key.startswith("SIM-MM-") else f"SIM-MM-{secrets.token_hex(8).upper()}"
        return True, sim_tx, f"https://pay.simulated.local/checkout/{sim_tx}", None

    payload = json.dumps(
        {
            "provider": settings.MOBILE_MONEY_PROVIDER,
            "reference": payment_reference,
            "order_reference": order_reference,
            "amount": float(amount),
            "currency": settings.MOBILE_MONEY_CURRENCY,
            "phone_number": phone_number,
        }
    ).encode("utf-8")
    req = url_request.Request(
        url=settings.MOBILE_MONEY_API_URL,
        data=payload,
        headers={
            "Authorization": f"Bearer {settings.MOBILE_MONEY_API_KEY}",
            "Content-Type": "application/json",
            "Idempotency-Key": idempotency_key,
        },
        method="POST",
    )
    try:
        with url_request.urlopen(req, timeout=12) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if 200 <= resp.status < 300:
                parsed = json.loads(raw) if raw else {}
                tx_id = str(
                    parsed.get("transaction_id")
                    or parsed.get("provider_transaction_id")
                    or parsed.get("id")
                    or idempotency_key
                )
                checkout_url = parsed.get("checkout_url") or parsed.get("payment_url")
                return True, tx_id, str(checkout_url) if checkout_url else None, None
            return False, None, None, f"HTTP {resp.status}"
    except url_error.HTTPError as exc:
        return False, None, None, f"HTTPError {exc.code}"
    except Exception as exc:
        return False, None, None, f"Erreur fournisseur Mobile Money : {str(exc)[:260]}"


def initiate_mobile_money_payment(
    db: Session,
    *,
    order_id: int,
    phone_number: str,
    amount: Decimal | None = None,
    idempotency_key: str | None = None,
    staff_user_id: int | None = None,
) -> Payment:
    """Initie une transaction Mobile Money idempotente pour une commande éligible."""
    shop_cfg = db.get(ShopSettings, 1)
    if shop_cfg is not None and not shop_cfg.accept_mobile_money:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Le paiement Mobile Money est actuellement désactivé",
        )
    if settings.is_production and not (
        settings.MOBILE_MONEY_ENABLED and settings.MOBILE_MONEY_API_URL and settings.MOBILE_MONEY_API_KEY
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Le paiement Mobile Money en ligne n'est pas configuré sur cet environnement",
        )

    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande introuvable")
    if order.status in (OrderStatus.CANCELLED, OrderStatus.REFUSED):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible d'initier un paiement sur une commande annulée ou refusée",
        )
    if order.balance_due <= Decimal("0.00"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cette commande est déjà intégralement réglée",
        )

    target_amount = (amount if amount is not None else order.balance_due).quantize(Decimal("0.01"))
    if target_amount > order.balance_due:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Le montant ({target_amount}) dépasse le solde restant dû ({order.balance_due})",
        )

    cleaned_idem = idempotency_key.strip() if idempotency_key else None
    if cleaned_idem:
        existing = db.scalar(
            select(Payment).where(
                Payment.order_id == order.id,
                Payment.external_reference == cleaned_idem,
            )
        )
        if existing is not None:
            return existing

    payment_ref = _generate_payment_ref()
    provider_idem = cleaned_idem or payment_ref
    ok, provider_tx_id, checkout_url, err_detail = call_provider_initiate(
        payment_reference=payment_ref,
        amount=target_amount,
        phone_number=phone_number,
        order_reference=order.reference,
        idempotency_key=provider_idem,
    )

    is_live = bool(
        settings.MOBILE_MONEY_ENABLED and settings.MOBILE_MONEY_API_URL and settings.MOBILE_MONEY_API_KEY
    )
    provider_label = settings.MOBILE_MONEY_PROVIDER.lower() if is_live else "simulated"

    payment = Payment(
        reference=payment_ref,
        order_id=order.id,
        recorded_by_user_id=staff_user_id,
        amount=target_amount,
        method=PaymentMethod.MOBILE_MONEY,
        status=PaymentStatus.PENDING if ok else PaymentStatus.REJECTED,
        external_reference=cleaned_idem or provider_tx_id,
        provider_name=provider_label,
        provider_transaction_id=provider_tx_id,
        checkout_url=checkout_url,
        provider_error=err_detail,
    )
    db.add(payment)
    db.flush()
    db.add(
        AuditLog(
            user_id=staff_user_id,
            action="initiate_mobile_money_payment",
            entity_type="payment",
            entity_id=str(payment.id),
            details=f"order={order.reference}, provider={provider_label}, tx={provider_tx_id}, ok={ok}",
        )
    )
    db.commit()
    db.refresh(payment)
    return payment


def process_mobile_money_webhook(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """Réconcilie de manière atomique et idempotente un callback opérateur Mobile Money."""
    tx_id = str(
        payload.get("provider_transaction_id")
        or payload.get("transaction_id")
        or payload.get("id")
        or ""
    ).strip()
    raw_status = str(payload.get("status", "")).strip().lower()
    if not tx_id or raw_status not in PROVIDER_STATUS_MAP:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Charge utile webhook Mobile Money incomplète ou statut inconnu",
        )

    payment = db.scalar(
        select(Payment).where(Payment.provider_transaction_id == tx_id).with_for_update()
    )
    if payment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transaction Mobile Money introuvable",
        )

    order = db.scalar(select(Order).where(Order.id == payment.order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande associée introuvable")

    target_status = PROVIDER_STATUS_MAP[raw_status]

    # Idempotence : un callback déjà appliqué pour le même statut ne fait aucune double opération
    if payment.status == target_status:
        return {
            "status": "ok",
            "processed": False,
            "idempotent_replay": True,
            "payment_id": payment.id,
            "payment_status": payment.status.value,
            "order_balance_due": order.balance_due,
        }

    if target_status == PaymentStatus.CONFIRMED and order.status in (OrderStatus.CANCELLED, OrderStatus.REFUSED):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible de confirmer un paiement sur une commande annulée ou refusée",
        )

    old_status = payment.status
    payment.status = target_status
    err_msg = payload.get("error_message") or payload.get("reason")
    if err_msg:
        payment.provider_error = str(err_msg)[:500]
    elif target_status == PaymentStatus.CONFIRMED:
        payment.provider_error = None

    recalculate_order_balance(order)

    db.add(
        AuditLog(
            user_id=None,
            action="mobile_money_webhook",
            entity_type="payment",
            entity_id=str(payment.id),
            details=f"tx={tx_id}, {old_status.value} -> {target_status.value}, balance={order.balance_due}",
        )
    )

    customer = db.get(Customer, order.customer_id)
    if customer is not None:
        if target_status == PaymentStatus.CONFIRMED:
            notification_service.send_notification(
                db,
                channel=NotificationChannel.IN_APP,
                title=f"Paiement confirmé ({order.reference})",
                message=f"Votre paiement Mobile Money de {payment.amount} a été confirmé. Solde restant : {order.balance_due}.",
                customer=customer,
                order_id=order.id,
                commit=False,
            )
        elif target_status == PaymentStatus.REJECTED:
            notification_service.send_notification(
                db,
                channel=NotificationChannel.IN_APP,
                title=f"Paiement refusé ({order.reference})",
                message=f"Votre tentative de paiement Mobile Money de {payment.amount} a échoué.",
                customer=customer,
                order_id=order.id,
                commit=False,
            )

    db.commit()
    db.refresh(payment)
    db.refresh(order)

    return {
        "status": "ok",
        "processed": True,
        "idempotent_replay": False,
        "payment_id": payment.id,
        "payment_status": payment.status.value,
        "order_balance_due": order.balance_due,
    }

