"""Service métier de parrainage multi-récompenses et de portefeuille non retirable.

Gère la génération des codes de parrainage clients, le rattachement anti-fraude
des filleuls, le déclenchement des récompenses (crédit portefeuille interne,
code de réduction individuel ou cadeau) à la finalisation de la première
commande du filleul, ainsi que le débit sécurisé du portefeuille sur une
commande (sans aucune possibilité de retrait en espèces).
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import secrets

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Customer,
    DiscountType,
    LoyaltyReward,
    Order,
    Promotion,
    Referral,
    ReferralRewardType,
    ReferralStatus,
    ShopSettings,
    WalletTransaction,
    WalletTransactionType,
)


def generate_unique_referral_code(db: Session) -> str:
    """Génère un code de parrainage court et unique pour un client."""
    for _ in range(10):
        candidate = f"PAR-{secrets.token_hex(3).upper()}"
        if db.scalar(select(Customer).where(Customer.referral_code == candidate)) is None:
            return candidate
    return f"PAR-{secrets.token_hex(5).upper()}"


def ensure_customer_referral_code(db: Session, customer: Customer) -> str:
    """Garantit qu'un client dispose d'un code de parrainage persistant."""
    if not customer.referral_code:
        customer.referral_code = generate_unique_referral_code(db)
        db.flush()
    return customer.referral_code


def attach_referral(db: Session, referred: Customer, referral_code: str) -> Referral:
    """Rattache un filleul à un parrain en bloquant l'auto-parrainage et les doublons."""
    shop_cfg = db.get(ShopSettings, 1)
    if shop_cfg is not None and not shop_cfg.referral_enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Le programme de parrainage est actuellement désactivé",
        )

    cleaned_code = referral_code.strip().upper()
    referrer = db.scalar(
        select(Customer).where(Customer.referral_code == cleaned_code, Customer.is_active.is_(True))
    )
    if referrer is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Code de parrainage introuvable",
        )
    if referrer.id == referred.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="L'auto-parrainage est interdit",
        )

    existing = db.scalar(select(Referral).where(Referral.referred_id == referred.id))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ce compte est déjà rattaché à un parrain",
        )

    referral = Referral(
        referrer_id=referrer.id,
        referred_id=referred.id,
        status=ReferralStatus.PENDING,
    )
    db.add(referral)
    db.flush()
    return referral


def debit_wallet_for_order(
    db: Session,
    customer_id: int,
    max_applicable_amount: Decimal,
    order: Order,
) -> Decimal:
    """Déduit tout ou partie du portefeuille client sur une commande de manière atomique.

    Le crédit interne n'est jamais retirable en espèces et ne peut dépasser ni
    le solde disponible ni le montant total de la commande.
    """
    if max_applicable_amount <= Decimal("0.00"):
        return Decimal("0.00")

    customer = db.scalar(select(Customer).where(Customer.id == customer_id).with_for_update())
    if customer is None or customer.wallet_balance <= Decimal("0.00"):
        return Decimal("0.00")

    debit_amount = min(customer.wallet_balance, max_applicable_amount).quantize(Decimal("0.01"))
    if debit_amount <= Decimal("0.00"):
        return Decimal("0.00")

    customer.wallet_balance = (customer.wallet_balance - debit_amount).quantize(Decimal("0.01"))
    db.add(
        WalletTransaction(
            customer_id=customer.id,
            order_id=order.id,
            transaction_type=WalletTransactionType.ORDER_DEBIT,
            amount=debit_amount,
            balance_after=customer.wallet_balance,
            description=f"Utilisation du crédit portefeuille sur la commande {order.reference}",
        )
    )
    return debit_amount


def refund_wallet_for_cancelled_order(db: Session, order: Order) -> Decimal:
    """Restitue le crédit portefeuille débité lorsqu'une commande est annulée ou refusée."""
    credit_to_refund = order.wallet_credit_used or Decimal("0.00")
    if credit_to_refund <= Decimal("0.00"):
        return Decimal("0.00")

    customer = db.scalar(select(Customer).where(Customer.id == order.customer_id).with_for_update())
    if customer is None:
        return Decimal("0.00")

    customer.wallet_balance = (customer.wallet_balance + credit_to_refund).quantize(Decimal("0.01"))
    order.wallet_credit_used = Decimal("0.00")
    db.add(
        WalletTransaction(
            customer_id=customer.id,
            order_id=order.id,
            transaction_type=WalletTransactionType.ADJUSTMENT,
            amount=credit_to_refund,
            balance_after=customer.wallet_balance,
            description=f"Remboursement crédit portefeuille suite à annulation/refus de {order.reference}",
        )
    )
    db.flush()
    return credit_to_refund


def process_referral_reward_on_order_completed(db: Session, order: Order) -> Referral | None:
    """Attribue la récompense au parrain lorsque la 1re commande éligible et réglée est terminée."""
    if order.balance_due > Decimal("0.00"):
        return None
    referral = db.scalar(
        select(Referral)
        .where(Referral.referred_id == order.customer_id, Referral.status == ReferralStatus.PENDING)
        .with_for_update()
    )
    if referral is None:
        return None

    shop_cfg = db.get(ShopSettings, 1)
    if shop_cfg is not None and not shop_cfg.referral_enabled:
        return None

    min_order = shop_cfg.referral_min_order_amount if shop_cfg else Decimal("5000.00")
    if order.total_amount < min_order:
        return None

    reward_type_raw = shop_cfg.referral_reward_type if shop_cfg else ReferralRewardType.WALLET_CREDIT.value
    reward_value = shop_cfg.referral_reward_value if shop_cfg else Decimal("1000.00")
    reward_label = shop_cfg.referral_reward_label if shop_cfg else "Récompense de parrainage"

    try:
        reward_type = ReferralRewardType(reward_type_raw)
    except ValueError:
        reward_type = ReferralRewardType.WALLET_CREDIT

    referrer = db.scalar(select(Customer).where(Customer.id == referral.referrer_id).with_for_update())
    if referrer is None:
        return None

    promo_code_generated: str | None = None

    if reward_type == ReferralRewardType.WALLET_CREDIT:
        credit = reward_value.quantize(Decimal("0.01"))
        referrer.wallet_balance = (referrer.wallet_balance + credit).quantize(Decimal("0.01"))
        db.add(
            WalletTransaction(
                customer_id=referrer.id,
                order_id=order.id,
                transaction_type=WalletTransactionType.REFERRAL_CREDIT,
                amount=credit,
                balance_after=referrer.wallet_balance,
                description=f"Crédit parrainage suite à la commande {order.reference}",
            )
        )
    elif reward_type == ReferralRewardType.DISCOUNT:
        now = datetime.now(timezone.utc)
        promo_code_generated = f"PARRAIN-{secrets.token_hex(3).upper()}"
        db.add(
            Promotion(
                name=f"{reward_label} ({referrer.first_name})",
                code=promo_code_generated,
                description="Réduction individuelle obtenue par parrainage",
                discount_type=DiscountType.FIXED,
                discount_value=reward_value.quantize(Decimal("0.01")),
                min_order_amount=Decimal("0.00"),
                start_date=now,
                end_date=now + timedelta(days=90),
                max_uses=1,
                is_active=True,
                is_public=False,
            )
        )
    elif reward_type == ReferralRewardType.GIFT:
        db.add(
            LoyaltyReward(
                customer_id=referrer.id,
                title="Cadeau de parrainage",
                description=reward_label,
                is_redeemed=False,
            )
        )

    referral.status = ReferralStatus.REWARDED
    referral.reward_type = reward_type
    referral.reward_value = reward_value.quantize(Decimal("0.01"))
    referral.reward_description = reward_label
    referral.triggered_order_id = order.id
    referral.promo_code_generated = promo_code_generated
    db.flush()
    return referral

