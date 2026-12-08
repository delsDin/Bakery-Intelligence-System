"""Opérations client étendues pour l'assistant conversationnel (web et WhatsApp).

Couvre le paiement Mobile Money, l'annulation de commande sous conditions,
le rappel sécurisé du code PIN, le parrainage et le portefeuille interne,
la soumission d'avis produit, la recherche par budget et l'escalade humaine.
"""

from datetime import datetime, timezone
from decimal import Decimal
import re
import unicodedata
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Customer,
    Notification,
    NotificationChannel,
    Order,
    OrderItem,
    OrderStatus,
    Product,
    ProductReview,
    ShopSettings,
)
from app.modules.assistants_whatsapp import escalation_service
from app.modules.orders import service as order_service
from app.modules.payments import provider_service
from app.modules.referrals import service as referral_service

ORDER_REF_RE = re.compile(r"CMD-\d{8}-[A-Z0-9]+", re.IGNORECASE)
BUDGET_RE = re.compile(r"(?:moins de|budget|max(?:imum)?)\s*(\d+(?:[.,]\d+)?)", re.IGNORECASE)
RATING_RE = re.compile(r"\b([1-5])\s*(?:/\s*5|etoiles?)\b", re.IGNORECASE)


def _normalize(text: str) -> str:
    """Supprime les accents et met la chaîne en minuscules."""
    decomposed = unicodedata.normalize("NFD", text.lower().strip())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _find_customer_order(db: Session, customer: Customer, question: str) -> Order | None:
    """Retrouve une commande du client par référence explicite ou la plus récente."""
    ref_match = ORDER_REF_RE.search(question)
    if ref_match:
        ref = ref_match.group(0).upper()
        return db.scalar(
            select(Order).where(Order.customer_id == customer.id, Order.reference == ref)
        )
    return db.scalar(
        select(Order)
        .where(Order.customer_id == customer.id)
        .order_by(Order.created_at.desc(), Order.id.desc())
        .limit(1)
    )


def try_handle_extended_customer_operation(
    db: Session,
    *,
    question: str,
    customer: Customer | None,
) -> dict[str, Any] | None:
    """Traite les opérations client avancées si le message correspond à une intention dédiée."""
    norm = _normalize(question)

    # 1. Escalade vers un conseiller humain / réclamation
    if any(kw in norm for kw in ("humain", "conseiller", "service client", "reclamation", "plainte", "parler a quelqu")):
        cfg = db.get(ShopSettings, 1)
        phone_info = f" au {cfg.phone}" if (cfg and cfg.phone) else ""
        hours_info = f" ({cfg.opening_hours})" if (cfg and cfg.opening_hours) else ""
        esc_data: dict[str, Any] = {"escalated": True, "shop_phone": cfg.phone if cfg else None}
        if customer is not None:
            esc = escalation_service.escalate_to_human(
                db=db,
                customer=customer,
                reason="demande_conseiller_ou_reclamation",
                message=question,
            )
            esc_data = {**esc_data, **esc}
        return {
            "assistant": "customer",
            "intent": "human_escalation",
            "answer": (
                f"Votre demande a été transmise à notre équipe. "
                f"Un membre de l'atelier va prendre le relais rapidement{phone_info}{hours_info}."
            ),
            "data": esc_data,
            "suggestions": ["Où en sont mes commandes ?", "Quels sont vos horaires ?"],
        }

    # 2. Recherche produits par budget maximal
    budget_match = BUDGET_RE.search(norm)
    if budget_match:
        max_budget = Decimal(budget_match.group(1).replace(",", "."))
        products = list(
            db.scalars(
                select(Product)
                .where(
                    Product.is_active.is_(True),
                    Product.is_available.is_(True),
                    Product.base_price <= max_budget,
                )
                .order_by(Product.base_price.asc())
                .limit(6)
            ).all()
        )
        if not products:
            return {
                "assistant": "customer",
                "intent": "catalog_budget_search",
                "answer": f"Aucun produit disponible n'est trouvé à moins de {float(max_budget):.0f} FCFA.",
                "data": {"max_budget": float(max_budget), "products": []},
                "suggestions": ["Quels sont vos produits disponibles ?"],
            }
        listing = ", ".join(f"{p.name} ({float(p.base_price):.0f} FCFA)" for p in products)
        return {
            "assistant": "customer",
            "intent": "catalog_budget_search",
            "answer": f"Produits disponibles jusqu'à {float(max_budget):.0f} FCFA : {listing}.",
            "data": {
                "max_budget": float(max_budget),
                "products": [{"id": p.id, "name": p.name, "base_price": float(p.base_price)} for p in products],
            },
            "suggestions": ["Je veux commander"],
        }

    # 3. Parrainage et solde portefeuille interne
    if any(kw in norm for kw in ("parrainage", "code parrain", "portefeuille", "wallet", "filleul")):
        if customer is None:
            return {
                "assistant": "customer",
                "intent": "referral_auth_required",
                "answer": "Connectez-vous à votre compte client pour consulter votre code de parrainage et votre solde portefeuille.",
                "data": {"requires_login": True},
                "suggestions": ["Quels sont vos produits disponibles ?"],
            }
        code = referral_service.ensure_customer_referral_code(db, customer)
        db.commit()
        balance = customer.wallet_balance
        return {
            "assistant": "customer",
            "intent": "customer_referral_wallet",
            "answer": (
                f"Votre code de parrainage personnel est : {code}. "
                f"Votre solde portefeuille interne disponible est de {float(balance):.0f} FCFA."
            ),
            "data": {"referral_code": code, "wallet_balance": float(balance)},
            "suggestions": ["Quels sont vos produits disponibles ?", "Où en sont mes commandes ?"],
        }

    # 4. Annulation d'une commande client (avant préparation uniquement)
    if ("annul" in norm and ("commande" in norm or ORDER_REF_RE.search(question) is not None)):
        is_policy_question = (
            ORDER_REF_RE.search(question) is None
            and any(w in norm for w in ("comment", "puis-je", "puis je", "peut-on", "peut on", "est-ce que", "politique", "possible"))
        )
        if is_policy_question:
            return {
                "assistant": "customer",
                "intent": "order_cancel_confirmation_needed",
                "answer": (
                    "Vous pouvez annuler une commande tant qu'elle n'est pas encore en préparation. "
                    "Pour confirmer l'annulation, précisez la référence (ex. 'Annuler ma commande CMD-...') ou écrivez 'Annuler ma commande'."
                ),
                "data": {"requires_confirmation": True},
                "suggestions": ["Où en sont mes commandes ?"],
            }
        if customer is None:
            return {
                "assistant": "customer",
                "intent": "order_cancel_auth_required",
                "answer": "Connectez-vous pour demander l'annulation d'une commande.",
                "data": {"requires_login": True},
                "suggestions": ["Quels sont vos horaires ?"],
            }
        target_order = _find_customer_order(db, customer, question)
        if target_order is None:
            return {
                "assistant": "customer",
                "intent": "order_cancel_not_found",
                "answer": "Aucune commande correspondante n'a été trouvée sur votre compte.",
                "data": {},
                "suggestions": ["Où en sont mes commandes ?"],
            }
        if target_order.status not in (OrderStatus.NEW, OrderStatus.CONFIRMED):
            return {
                "assistant": "customer",
                "intent": "order_cancel_not_allowed",
                "answer": (
                    f"La commande {target_order.reference} est déjà au statut '{target_order.status.value}' "
                    "et ne peut plus être annulée automatiquement. Demandez à parler à un conseiller humain."
                ),
                "data": {"reference": target_order.reference, "status": target_order.status.value},
                "suggestions": ["Parler à un conseiller humain"],
            }
        cancelled = order_service.transition_order_status(
            db=db,
            order_id=target_order.id,
            new_status=OrderStatus.CANCELLED,
            staff_user_id=None,
        )
        return {
            "assistant": "customer",
            "intent": "order_cancelled_by_customer",
            "answer": (
                f"Votre commande {cancelled.reference} a bien été annulée. "
                "Les éventuels crédits portefeuille ou paiements enregistrés ont été régularisés."
            ),
            "data": {"order_id": cancelled.id, "reference": cancelled.reference, "status": cancelled.status.value},
            "suggestions": ["Quels sont vos produits disponibles ?"],
        }

    # 5. Paiement Mobile Money d'une commande
    if any(kw in norm for kw in ("payer ma commande", "payer cmd-", "mobile money", "lien de paiement", "regler ma commande")):
        if customer is None:
            return {
                "assistant": "customer",
                "intent": "payment_auth_required",
                "answer": "Connectez-vous à votre compte client pour initier un paiement Mobile Money.",
                "data": {"requires_login": True},
                "suggestions": ["Quels sont vos produits disponibles ?"],
            }
        target_order = _find_customer_order(db, customer, question)
        if target_order is None:
            return {
                "assistant": "customer",
                "intent": "payment_order_not_found",
                "answer": "Aucune commande à régler n'a été trouvée sur votre compte.",
                "data": {},
                "suggestions": ["Quels sont vos produits disponibles ?"],
            }
        try:
            payment = provider_service.initiate_mobile_money_payment(
                db=db,
                order_id=target_order.id,
                phone_number=customer.phone,
            )
        except HTTPException as exc:
            return {
                "assistant": "customer",
                "intent": "payment_initiation_error",
                "answer": str(exc.detail),
                "data": {"reference": target_order.reference, "status_code": exc.status_code},
                "suggestions": ["Où en sont mes commandes ?"],
            }
        link_part = f" Lien de paiement : {payment.checkout_url}" if payment.checkout_url else ""
        return {
            "assistant": "customer",
            "intent": "payment_initiated",
            "answer": (
                f"Paiement Mobile Money initié pour la commande {target_order.reference} "
                f"({float(payment.amount):.0f} FCFA).{link_part}"
            ),
            "data": {
                "order_id": target_order.id,
                "reference": target_order.reference,
                "payment_id": payment.id,
                "amount": float(payment.amount),
                "checkout_url": payment.checkout_url,
                "provider_transaction_id": payment.provider_transaction_id,
            },
            "suggestions": ["Où en sont mes commandes ?"],
        }

    # 6. Rappel sécurisé du code PIN de livraison (client propriétaire uniquement)
    if re.search(r"\bpin\b", norm) or "code de livraison" in norm or "code livraison" in norm:
        if customer is None:
            return {
                "assistant": "customer",
                "intent": "pin_auth_required",
                "answer": "Connectez-vous pour consulter votre code PIN de livraison.",
                "data": {"requires_login": True},
                "suggestions": ["Quels sont vos horaires ?"],
            }
        target_order = _find_customer_order(db, customer, question)
        if target_order is None or target_order.delivery is None or not target_order.delivery.delivery_pin:
            return {
                "assistant": "customer",
                "intent": "delivery_pin_not_found",
                "answer": "Aucune livraison active avec code PIN n'est associée à votre dernière commande.",
                "data": {},
                "suggestions": ["Où en sont mes commandes ?"],
            }
        return {
            "assistant": "customer",
            "intent": "delivery_pin_info",
            "answer": (
                f"Pour votre commande {target_order.reference} (livraison '{target_order.delivery.status.value}'), "
                f"votre code PIN à remettre au livreur est : {target_order.delivery.delivery_pin}."
            ),
            "data": {
                "reference": target_order.reference,
                "delivery_status": target_order.delivery.status.value,
                "delivery_pin": target_order.delivery.delivery_pin,
            },
            "suggestions": ["Où en sont mes commandes ?"],
        }

    # 7. Dépôt d'un avis client sur un produit (ex: "Avis 5/5 sur Tarte Citron : délicieuse")
    if "avis" in norm and RATING_RE.search(norm):
        if customer is None:
            return {
                "assistant": "customer",
                "intent": "review_auth_required",
                "answer": "Connectez-vous pour publier un avis sur un produit.",
                "data": {"requires_login": True},
                "suggestions": ["Quels sont vos produits disponibles ?"],
            }
        rating_match = RATING_RE.search(norm)
        rating = int(rating_match.group(1)) if rating_match else 5
        products = list(db.scalars(select(Product).where(Product.is_active.is_(True))).all())
        matched_product = next((p for p in products if _normalize(p.name) in norm), None)
        if matched_product is None:
            return {
                "assistant": "customer",
                "intent": "review_product_not_found",
                "answer": "Précisez le nom du produit concerné (ex. 'Avis 5/5 sur Tarte Citron : délicieuse').",
                "data": {},
                "suggestions": ["Quels sont vos produits disponibles ?"],
            }
        has_ordered = db.scalar(
            select(OrderItem.id)
            .join(Order, Order.id == OrderItem.order_id)
            .where(
                Order.customer_id == customer.id,
                OrderItem.product_id == matched_product.id,
                Order.status.notin_([OrderStatus.CANCELLED, OrderStatus.REFUSED]),
            )
            .limit(1)
        )
        if has_ordered is None:
            return {
                "assistant": "customer",
                "intent": "review_not_eligible",
                "answer": f"Vous devez avoir commandé '{matched_product.name}' pour laisser un avis dessus.",
                "data": {"product_id": matched_product.id},
                "suggestions": ["Où en sont mes commandes ?"],
            }
        comment = question.split(":", 1)[1].strip() if ":" in question else question.strip()
        review = ProductReview(
            customer_id=customer.id,
            product_id=matched_product.id,
            rating=rating,
            comment=comment[:1000],
            is_approved=False,
        )
        db.add(review)
        db.commit()
        db.refresh(review)
        return {
            "assistant": "customer",
            "intent": "review_submitted",
            "answer": (
                f"Merci pour votre avis ({rating}/5) sur {matched_product.name}. "
                "Il a bien été enregistré et sera publié après validation."
            ),
            "data": {"review_id": review.id, "product_id": matched_product.id, "rating": rating},
            "suggestions": ["Quels sont vos produits disponibles ?"],
        }

    return None
