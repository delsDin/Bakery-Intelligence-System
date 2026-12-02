"""Routeur REST des paiements manuels, acomptes et intégration Mobile Money."""

import hmac
import json

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import bearer_scheme, get_current_customer, require_permission
from app.core.database import get_db
from app.core.modules import require_module
from app.core.permissions import permission_registry
from app.core.security import decode_access_token
from app.models import Customer, Order, Payment, User
from app.modules.payments import provider_service, service as payment_service
from app.modules.payments.permissions import PAYMENTS_READ, PAYMENTS_RECORD, PAYMENTS_UPDATE
from app.modules.payments.schemas import (
    MobileMoneyInitiateRequest,
    MobileMoneyProviderStatusOut,
    MobileMoneyWebhookAckOut,
    PaymentCreate,
    PaymentOut,
    PaymentUpdate,
)

router = APIRouter(
    prefix="/api/payments",
    tags=["Paiements"],
    dependencies=[Depends(require_module("payments"))],
)


@router.post("", response_model=PaymentOut, status_code=status.HTTP_201_CREATED)
def record_payment(
    payload: PaymentCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(PAYMENTS_RECORD)),
):
    """Enregistre manuellement un paiement espèces ou Mobile Money."""
    return payment_service.record_payment(db, payload, staff.id)


@router.patch("/{payment_id}", response_model=PaymentOut)
def update_payment_status(
    payment_id: int,
    payload: PaymentUpdate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(PAYMENTS_UPDATE)),
):
    """Met à jour le statut d'un paiement et recalcule le solde de la commande."""
    return payment_service.update_payment_status(
        db, payment_id, payload.status, payload.external_reference, staff.id
    )


@router.get("/customer/mine", response_model=list[PaymentOut])
def list_my_payments(
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Retourne l'historique paginé des paiements du client connecté."""
    stmt = (
        select(Payment)
        .join(Order, Order.id == Payment.order_id)
        .where(Order.customer_id == customer.id)
        .order_by(Payment.id.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


@router.get("", response_model=list[PaymentOut])
def list_payments(
    order_id: int | None = None,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(PAYMENTS_READ)),
):
    """Liste paginée des paiements pour le back-office."""
    stmt = select(Payment)
    if order_id is not None:
        stmt = stmt.where(Payment.order_id == order_id)
    return list(db.scalars(stmt.order_by(Payment.id.desc()).offset(skip).limit(limit)).all())


@router.get("/mobile-money/status", response_model=MobileMoneyProviderStatusOut)
def get_mobile_money_status(
    _: User = Depends(require_permission(PAYMENTS_READ)),
):
    """Retourne l'état opérationnel de l'adaptateur Mobile Money."""
    return provider_service.get_mobile_money_provider_status()


@router.post("/mobile-money/initiate", response_model=PaymentOut, status_code=status.HTTP_201_CREATED)
def initiate_mobile_money(
    payload: MobileMoneyInitiateRequest,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
):
    """Initie un paiement Mobile Money pour une commande (client, invité avec guest_token ou staff)."""
    order = db.get(Order, payload.order_id)
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande introuvable")

    staff_user_id: int | None = None
    authorized = False

    if payload.guest_token is not None:
        if order.guest_access_token and hmac.compare_digest(
            payload.guest_token.strip(), order.guest_access_token
        ):
            authorized = True
    elif credentials is not None:
        try:
            claims = decode_access_token(credentials.credentials, expected_type="access")
        except jwt.PyJWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Jeton d'authentification invalide ou expiré",
            ) from exc
        account_type = claims.get("account_type")
        sub_id = int(claims["sub"])
        tv = claims.get("tv")
        if account_type == "customer":
            cust = db.get(Customer, sub_id)
            if cust and cust.is_active and cust.token_version == tv and order.customer_id == cust.id:
                authorized = True
        elif account_type == "staff":
            user = db.get(User, sub_id)
            if (
                user
                and user.is_active
                and user.token_version == tv
                and permission_registry.has_permission(user.role_codes, PAYMENTS_RECORD)
            ):
                authorized = True
                staff_user_id = user.id

    if not authorized:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Accès non autorisé pour initier le paiement de cette commande",
        )

    return provider_service.initiate_mobile_money_payment(
        db=db,
        order_id=order.id,
        phone_number=payload.phone_number,
        amount=payload.amount,
        idempotency_key=payload.idempotency_key,
        staff_user_id=staff_user_id,
    )


@router.post("/mobile-money/webhook", response_model=MobileMoneyWebhookAckOut)
async def receive_mobile_money_webhook(
    request: Request,
    db: Session = Depends(get_db),
):
    """Reçoit et réconcilie les callbacks opérateur Mobile Money après vérification HMAC."""
    raw_body = await request.body()
    signature = request.headers.get("X-MobileMoney-Signature")
    if not provider_service.verify_webhook_signature(raw_body, signature):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Signature webhook Mobile Money invalide",
        )

    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Charge utile JSON invalide",
        ) from exc

    return provider_service.process_mobile_money_webhook(db=db, payload=payload)
