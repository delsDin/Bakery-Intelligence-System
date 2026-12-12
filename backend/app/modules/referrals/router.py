"""Routeur REST pour le programme de parrainage et le portefeuille interne client.

Permet aux clients de consulter leur code de parrainage, leurs filleuls, leur
solde portefeuille non retirable et l'historique des transactions, et à
l'administration de superviser l'ensemble des parrainages.
"""

from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, require_permission
from app.core.database import get_db
from app.core.modules import require_module
from app.modules.referrals.permissions import REFERRALS_SUPERVISE
from app.models import (
    Customer,
    Referral,
    ReferralRewardType,
    ReferralStatus,
    User,
    WalletTransaction,
    WalletTransactionType,
)
from app.modules.referrals import service as referral_service

router = APIRouter(prefix="/api/referrals", tags=["Parrainage et Portefeuille"], dependencies=[Depends(require_module("referrals"))])


class ReferralOut(BaseModel):
    """Représentation d'un parrainage enregistré."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    referrer_id: int
    referred_id: int
    status: ReferralStatus
    reward_type: ReferralRewardType | None
    reward_value: Decimal
    reward_description: str | None
    triggered_order_id: int | None
    promo_code_generated: str | None
    created_at: datetime


class WalletTransactionOut(BaseModel):
    """Écriture du grand livre du portefeuille client interne."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    order_id: int | None
    transaction_type: WalletTransactionType
    amount: Decimal
    balance_after: Decimal
    description: str
    created_at: datetime


class MyReferralSummaryOut(BaseModel):
    """Synthèse parrainage et portefeuille du client connecté."""

    referral_code: str
    wallet_balance: Decimal
    wallet_withdrawable: bool = False
    referrals_count: int
    rewarded_count: int
    referrals: list[ReferralOut]


class MyWalletOut(BaseModel):
    """Solde et historique des mouvements du portefeuille client interne."""

    wallet_balance: Decimal
    wallet_withdrawable: bool = False
    transactions: list[WalletTransactionOut]


@router.get("/me", response_model=MyReferralSummaryOut)
def get_my_referrals(
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Retourne le code de parrainage, les filleuls et le solde portefeuille du client."""
    code = referral_service.ensure_customer_referral_code(db, customer)
    db.commit()

    referrals = list(
        db.scalars(
            select(Referral)
            .where(Referral.referrer_id == customer.id)
            .order_by(Referral.created_at.desc())
        ).all()
    )
    rewarded = sum(1 for r in referrals if r.status == ReferralStatus.REWARDED)
    return MyReferralSummaryOut(
        referral_code=code,
        wallet_balance=customer.wallet_balance,
        wallet_withdrawable=False,
        referrals_count=len(referrals),
        rewarded_count=rewarded,
        referrals=[ReferralOut.model_validate(r) for r in referrals],
    )


@router.get("/wallet/me", response_model=MyWalletOut)
def get_my_wallet(
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Retourne le solde interne non retirable et l'historique des transactions."""
    txs = list(
        db.scalars(
            select(WalletTransaction)
            .where(WalletTransaction.customer_id == customer.id)
            .order_by(WalletTransaction.id.desc())
            .offset(skip)
            .limit(limit)
        ).all()
    )
    return MyWalletOut(
        wallet_balance=customer.wallet_balance,
        wallet_withdrawable=False,
        transactions=[WalletTransactionOut.model_validate(tx) for tx in txs],
    )


@router.get("", response_model=list[ReferralOut])
def list_all_referrals(
    status_filter: ReferralStatus | None = Query(default=None, alias="status"),
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(REFERRALS_SUPERVISE)),
):
    """Liste l'ensemble des parrainages pour le suivi back-office."""
    stmt = select(Referral)
    if status_filter is not None:
        stmt = stmt.where(Referral.status == status_filter)
    return list(db.scalars(stmt.order_by(Referral.id.desc()).offset(skip).limit(limit)).all())

