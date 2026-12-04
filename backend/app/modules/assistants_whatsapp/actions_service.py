"""Service de commande conversationnelle client et d'actions confirmées personnel.

Gère les sessions de panier conversationnel multi-étapes (web et WhatsApp)
aboutissant à la création de commandes via order_service, ainsi que le cycle
proposer puis confirmer des modifications effectuées par l'assistant interne
sous contrôle RBAC et journalisation d'audit.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import re
import unicodedata
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AssistantPendingAction,
    AssistantSession,
    AuditLog,
    Customer,
    DeliveryZone,
    Ingredient,
    Order,
    OrderChannel,
    OrderStatus,
    PendingActionStatus,
    Product,
    ReceptionMode,
    StockMovementType,
    User,
)
from app.core.security import normalize_phone
from app.modules.production_inventory.schemas import StockMovementCreate
from app.modules.orders.schemas import DeliveryInput, OrderCreate, OrderItemCreate
from app.modules.orders import service as order_service
from app.modules.production_inventory import service as inventory_service

ORDER_REF_RE = re.compile(r"CMD-\d{8}-[A-Z0-9]+", re.IGNORECASE)
NUMBER_RE = re.compile(r"(\d+(?:[.,]\d+)?)")
PHONE_RE = re.compile(r"\+?\d[\d\s\-]{6,18}\d")
PROMO_CODE_RE = re.compile(r"(?:code\s+promo|promo|code)\s+([A-Z0-9_-]{3,32})", re.IGNORECASE)

FRENCH_NUMBER_WORDS: dict[str, int] = {
    "un": 1,
    "une": 1,
    "deux": 2,
    "trois": 3,
    "quatre": 4,
    "cinq": 5,
    "six": 6,
    "sept": 7,
    "huit": 8,
    "neuf": 9,
    "dix": 10,
    "onze": 11,
    "douze": 12,
    "treize": 13,
    "quatorze": 14,
    "quinze": 15,
    "seize": 16,
    "vingt": 20,
}

ACTIVE_ORDER_STATES: tuple[str, ...] = (
    "collecting_delivery",
    "collecting_address",
    "collecting_customer_name",
    "collecting_phone",
    "awaiting_confirmation",
)

DELIVERY_FILLER_WORDS: frozenset[str] = frozenset(
    {
        "je",
        "veux",
        "voudrais",
        "souhaite",
        "prefer",
        "prefere",
        "une",
        "un",
        "la",
        "le",
        "en",
        "de",
        "du",
        "des",
        "pour",
        "par",
        "livraison",
        "livrer",
        "livrez",
        "a",
        "au",
        "aux",
        "svp",
        "merci",
        "oui",
        "domicile",
        "chez",
        "moi",
    }
)


def _normalize(text: str) -> str:
    """Supprime les accents et met la chaîne en minuscules."""
    decomposed = unicodedata.normalize("NFD", text.lower().strip())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _ensure_aware(dt: datetime) -> datetime:
    """Normalise un horodatage naïf en UTC."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _extract_quantity(norm_text: str) -> int | None:
    """Extrait une quantité entière exprimée en chiffres ou en toutes lettres en français."""
    qty_match = NUMBER_RE.search(norm_text)
    if qty_match:
        return max(1, int(float(qty_match.group(1).replace(",", "."))))
    for word, value in FRENCH_NUMBER_WORDS.items():
        if re.search(rf"\b{word}\b", norm_text):
            return value
    return None


def _has_explicit_address(norm_text: str) -> bool:
    """Indique si un message de livraison contient déjà une adresse ou un quartier précis."""
    tokens = [tok for tok in re.findall(r"[a-z0-9]+", norm_text) if tok not in DELIVERY_FILLER_WORDS]
    return any(len(tok) >= 3 for tok in tokens)


def _split_full_name(raw_name: str) -> tuple[str, str]:
    """Découpe un nom complet saisi par le client en (prénom, nom)."""
    cleaned = " ".join(raw_name.strip().split())
    parts = cleaned.split(" ", 1)
    first = parts[0][:100]
    last = parts[1][:100] if len(parts) > 1 else "-"
    return first, last


def _recompute_draft_cart(db: Session, draft: dict[str, Any]) -> None:
    """Recalcule le libellé et le sous-total d'un brouillon multi-produits."""
    total = Decimal("0.00")
    parts: list[str] = []
    for item in draft["items"]:
        prod = db.get(Product, item["product_id"])
        unit_price = prod.base_price if prod is not None else Decimal("0.00")
        total += unit_price * Decimal(item["quantity"])
        parts.append(f"{item['quantity']}x {item['product_name']}")
    draft["subtotal"] = str(total.quantize(Decimal("0.01")))
    draft["summary"] = ", ".join(parts)


def _build_confirmation_reply(session: AssistantSession, draft: dict[str, Any]) -> dict[str, Any]:
    """Construit la réponse récapitulative avant confirmation finale."""
    subtotal = Decimal(str(draft["subtotal"]))
    fee = Decimal(str(draft.get("delivery_fee", "0.00")))
    total = subtotal + fee

    if draft["reception_mode"] == "livraison":
        zone_name = draft.get("zone_name")
        zone_label = f" (zone {zone_name}, frais {float(fee):.0f} FCFA)" if zone_name else ""
        addr = draft.get("address")
        addr_label = f" à l'adresse : {addr}" if addr else ""
        mode_desc = f"en livraison{zone_label}{addr_label}"
    else:
        mode_desc = "en retrait à l'atelier"

    contact_parts: list[str] = []
    if draft.get("recipient_name"):
        contact_parts.append(f"Client : {draft['recipient_name']}")
    if draft.get("contact_phone"):
        contact_parts.append(f"Tél : {draft['contact_phone']}")
    if draft.get("promotion_code"):
        contact_parts.append(f"Promo : {draft['promotion_code']}")
    if draft.get("custom_message"):
        contact_parts.append(f"Message : {draft['custom_message']}")
    contact_suffix = f" ({', '.join(contact_parts)})" if contact_parts else ""

    return {
        "assistant": "customer",
        "intent": "order_awaiting_confirmation",
        "answer": (
            f"Récapitulatif : {draft['summary']} {mode_desc}{contact_suffix}. "
            f"Total estimé : {float(total):.0f} FCFA. "
            "Confirmez-vous cette commande ? (oui / non, ou 'ajouter ...' / 'code promo ...' / nouvelle quantité)"
        ),
        "data": {
            "session_id": session.id,
            "state": "awaiting_confirmation",
            "delivery_fee": float(fee),
            "total_amount": float(total),
            "address": draft.get("address"),
            "recipient_name": draft.get("recipient_name"),
            "contact_phone": draft.get("contact_phone"),
            "promotion_code": draft.get("promotion_code"),
            "custom_message": draft.get("custom_message"),
            "items": draft["items"],
        },
        "suggestions": ["Oui, je confirme", "Non, annuler"],
    }


def _advance_order_draft(
    db: Session,
    session: AssistantSession,
    draft: dict[str, Any],
    customer: Customer,
    channel: str,
) -> dict[str, Any]:
    """Fait avancer la session vers la prochaine information manquante ou le récapitulatif."""
    if draft.get("reception_mode") == "livraison" and not draft.get("address"):
        session.draft_json = json.dumps(draft)
        session.state = "collecting_address"
        db.commit()
        return {
            "assistant": "customer",
            "intent": "order_collecting_address",
            "answer": "Quelle est votre adresse précise de livraison (quartier, rue ou repère) ?",
            "data": {"session_id": session.id, "state": "collecting_address"},
            "suggestions": ["Annuler"],
        }

    if channel == "whatsapp" and not draft.get("recipient_name"):
        session.draft_json = json.dumps(draft)
        session.state = "collecting_customer_name"
        db.commit()
        return {
            "assistant": "customer",
            "intent": "order_collecting_customer_name",
            "answer": "Quel est votre nom et prénom pour enregistrer la commande ?",
            "data": {"session_id": session.id, "state": "collecting_customer_name"},
            "suggestions": ["Annuler"],
        }

    if channel == "whatsapp" and not draft.get("contact_phone"):
        session.draft_json = json.dumps(draft)
        session.state = "collecting_phone"
        db.commit()
        return {
            "assistant": "customer",
            "intent": "order_collecting_phone",
            "answer": (
                f"Quel numéro d'appel souhaitez-vous communiquer pour cette commande ? "
                f"(Répondez 'même' pour utiliser {customer.phone})"
            ),
            "data": {"session_id": session.id, "state": "collecting_phone"},
            "suggestions": ["Même numéro", "Annuler"],
        }

    session.draft_json = json.dumps(draft)
    session.state = "awaiting_confirmation"
    db.commit()
    return _build_confirmation_reply(session, draft)


def _get_active_customer_session(db: Session, customer_id: int, channel: str) -> AssistantSession | None:
    """Retourne la session conversationnelle active et non expirée d'un client."""
    now = datetime.now(timezone.utc)
    session = db.scalar(
        select(AssistantSession)
        .where(
            AssistantSession.customer_id == customer_id,
            AssistantSession.channel == channel,
            AssistantSession.state.in_(ACTIVE_ORDER_STATES),
        )
        .order_by(AssistantSession.id.desc())
    )
    if session is None:
        return None
    if _ensure_aware(session.expires_at) < now:
        session.state = "expired"
        db.commit()
        return None
    return session


def _find_matching_product(db: Session, norm_text: str) -> Product | None:
    """Recherche le produit actif le plus pertinent cité dans un message client."""
    products = list(
        db.scalars(
            select(Product).where(Product.is_active.is_(True), Product.is_available.is_(True))
        ).all()
    )
    # Priorité à une correspondance complète du nom normalisé
    for prod in products:
        if _normalize(prod.name) in norm_text:
            return prod
    # Sinon correspondance sur un mot significatif d'au moins 4 lettres
    for prod in products:
        tokens = [w for w in _normalize(prod.name).split() if len(w) >= 4]
        if any(tok in norm_text for tok in tokens):
            return prod
    return None


def try_handle_customer_order_flow(
    db: Session,
    question: str,
    customer: Customer | None,
    channel: str = "web",
) -> dict[str, Any] | None:
    """Intercepte et fait avancer un parcours de commande conversationnelle client.

    Retourne un dictionnaire de réponse si le message relève d'une commande en
    cours ou d'une intention de commande, sinon None pour laisser le moteur
    d'information répondre.
    """
    norm = _normalize(question)
    active_session = (
        _get_active_customer_session(db, customer.id, channel)
        if customer is not None
        else None
    )

    # Annulation explicite d'une session en cours
    if active_session is not None and any(w in norm for w in ("annule", "stop", "abandon", "non")):
        active_session.state = "cancelled"
        db.commit()
        return {
            "assistant": "customer",
            "intent": "order_draft_cancelled",
            "answer": "Votre commande en cours a été annulée. N'hésitez pas si vous souhaitez commander autre chose.",
            "data": {"session_id": active_session.id, "state": "cancelled"},
            "suggestions": ["Quels sont vos produits disponibles ?", "Quelles sont les promotions actives ?"],
        }

    # Étape finale : confirmation explicite, modification de quantité ou création réelle
    if active_session is not None and active_session.state == "awaiting_confirmation" and customer is not None:
        draft = json.loads(active_session.draft_json)
        if any(w in norm for w in ("oui", "confirme", "valide", "ok", "d'accord", "daccord")):
            recipient_name = draft.get("recipient_name") or f"{customer.first_name} {customer.last_name}".strip()
            contact_phone = draft.get("contact_phone") or customer.phone
            if draft.get("recipient_name") and customer.last_name in ("", "-", "WhatsApp"):
                first, last = _split_full_name(draft["recipient_name"])
                customer.first_name = first
                customer.last_name = last

            delivery_input = None
            if draft["reception_mode"] == "livraison":
                delivery_input = DeliveryInput(
                    recipient_name=recipient_name,
                    recipient_phone=contact_phone,
                    address=draft.get("address") or "Adresse à confirmer",
                    zone_id=draft.get("zone_id"),
                    zone=draft.get("zone_name"),
                    fee=Decimal(str(draft.get("delivery_fee", "0.00"))),
                )
            note_parts: list[str] = []
            if draft.get("recipient_name") or draft.get("contact_phone"):
                note_parts.append(f"Contact commande : {recipient_name} ({contact_phone})")
            if draft.get("custom_message"):
                note_parts.append(f"Message client : {draft['custom_message']}")
            special_notes = " | ".join(note_parts) if note_parts else None
            payload = OrderCreate(
                channel=OrderChannel(channel),
                reception_mode=ReceptionMode(draft["reception_mode"]),
                special_instructions=special_notes,
                promotion_code=draft.get("promotion_code"),
                items=[
                    OrderItemCreate(
                        product_id=item["product_id"],
                        quantity=item["quantity"],
                        custom_message=draft.get("custom_message"),
                    )
                    for item in draft["items"]
                ],
                delivery=delivery_input,
            )
            order = order_service.create_order(
                db=db,
                payload=payload,
                customer_id=customer.id,
                created_by_user_id=None,
            )
            active_session.state = "completed"
            db.commit()

            pin_part = (
                f" Code PIN de livraison : {order.delivery.delivery_pin}."
                if order.delivery and order.delivery.delivery_pin
                else ""
            )
            return {
                "assistant": "customer",
                "intent": "order_created",
                "answer": (
                    f"Votre commande {order.reference} est enregistrée pour un total de "
                    f"{float(order.total_amount):.0f} FCFA.{pin_part}"
                ),
                "data": {
                    "order_id": order.id,
                    "reference": order.reference,
                    "channel": order.channel.value,
                    "total_amount": float(order.total_amount),
                    "delivery_pin": order.delivery.delivery_pin if order.delivery else None,
                },
                "suggestions": ["Où en sont mes commandes ?", "Quels sont vos horaires ?"],
            }

        # Application d'un code promotionnel avant confirmation
        promo_match = PROMO_CODE_RE.search(question)
        if promo_match:
            draft["promotion_code"] = promo_match.group(1).upper()
            active_session.draft_json = json.dumps(draft)
            db.commit()
            return _build_confirmation_reply(active_session, draft)

        # Ajout d'un message personnalisé sur gâteau / commande
        if norm.startswith("message") and ":" in question:
            custom_msg = question.split(":", 1)[1].strip()[:250]
            if custom_msg:
                draft["custom_message"] = custom_msg
                active_session.draft_json = json.dumps(draft)
                db.commit()
                return _build_confirmation_reply(active_session, draft)

        # Ajout d'un produit supplémentaire dans le panier multi-produits
        if any(w in norm for w in ("ajouter", "ajoute", "plus ", "rajoute")):
            added_prod = _find_matching_product(db, norm)
            if added_prod is not None:
                added_qty = _extract_quantity(norm) or 1
                existing = next((it for it in draft["items"] if it["product_id"] == added_prod.id), None)
                if existing is not None:
                    existing["quantity"] += added_qty
                else:
                    draft["items"].append(
                        {"product_id": added_prod.id, "product_name": added_prod.name, "quantity": added_qty}
                    )
                _recompute_draft_cart(db, draft)
                active_session.draft_json = json.dumps(draft)
                db.commit()
                return _build_confirmation_reply(active_session, draft)

        # Retrait d'un produit du panier multi-produits
        if any(w in norm for w in ("retirer", "retire", "supprimer", "enlever")):
            removed_prod = _find_matching_product(db, norm)
            if removed_prod is not None and len(draft["items"]) > 1:
                draft["items"] = [it for it in draft["items"] if it["product_id"] != removed_prod.id]
                _recompute_draft_cart(db, draft)
                active_session.draft_json = json.dumps(draft)
                db.commit()
                return _build_confirmation_reply(active_session, draft)

        # Permettre la correction de quantité ou de produit avant confirmation
        new_qty = _extract_quantity(norm)
        new_product = _find_matching_product(db, norm)
        if new_qty is not None or new_product is not None:
            current_item = draft["items"][0]
            target_product = new_product or db.get(Product, current_item["product_id"])
            if target_product is not None:
                updated_qty = new_qty if new_qty is not None else current_item["quantity"]
                existing = next((it for it in draft["items"] if it["product_id"] == target_product.id), None)
                if existing is not None:
                    existing["quantity"] = updated_qty
                else:
                    draft["items"][0] = {
                        "product_id": target_product.id,
                        "product_name": target_product.name,
                        "quantity": updated_qty,
                    }
                _recompute_draft_cart(db, draft)
                active_session.draft_json = json.dumps(draft)
                db.commit()
                return _build_confirmation_reply(active_session, draft)

        return {
            "assistant": "customer",
            "intent": "order_awaiting_confirmation",
            "answer": "Répondez 'oui' pour confirmer, 'non' pour annuler, ou indiquez une nouvelle quantité (ex. '2 Tarte Citron').",
            "data": {"session_id": active_session.id, "state": "awaiting_confirmation"},
            "suggestions": ["Oui, je confirme", "Non, annuler"],
        }

    # Étape 2b : collecte de l'adresse de livraison
    if active_session is not None and active_session.state == "collecting_address" and customer is not None:
        raw_addr = question.strip()
        if len(raw_addr) < 3:
            return {
                "assistant": "customer",
                "intent": "order_collecting_address",
                "answer": "Veuillez indiquer une adresse de livraison plus précise (quartier, rue ou repère).",
                "data": {"session_id": active_session.id, "state": "collecting_address"},
                "suggestions": ["Annuler"],
            }
        draft = json.loads(active_session.draft_json)
        zones = list(db.scalars(select(DeliveryZone).where(DeliveryZone.is_active.is_(True))).all())
        matched_zone = next((z for z in zones if _normalize(z.name) in norm), None)
        if matched_zone is not None:
            draft["zone_id"] = matched_zone.id
            draft["zone_name"] = matched_zone.name
            draft["delivery_fee"] = str(matched_zone.fee)
        draft["address"] = raw_addr
        return _advance_order_draft(db, active_session, draft, customer, channel)

    # Étape 2c : collecte du nom et prénom du client
    if active_session is not None and active_session.state == "collecting_customer_name" and customer is not None:
        raw_name = " ".join(question.strip().split())
        if len(raw_name) < 2 or len(raw_name.split()) < 2:
            return {
                "assistant": "customer",
                "intent": "order_collecting_customer_name",
                "answer": "Veuillez indiquer votre prénom et votre nom complet (ex. Amina Diallo).",
                "data": {"session_id": active_session.id, "state": "collecting_customer_name"},
                "suggestions": ["Annuler"],
            }
        draft = json.loads(active_session.draft_json)
        draft["recipient_name"] = raw_name
        first, last = _split_full_name(raw_name)
        customer.first_name = first
        customer.last_name = last
        return _advance_order_draft(db, active_session, draft, customer, channel)

    # Étape 2d : collecte du numéro d'appel
    if active_session is not None and active_session.state == "collecting_phone" and customer is not None:
        draft = json.loads(active_session.draft_json)
        if any(w in norm for w in ("meme", "oui", "pareil", "celui", "whatsapp", "identique")):
            draft["contact_phone"] = customer.phone
            return _advance_order_draft(db, active_session, draft, customer, channel)

        phone_match = PHONE_RE.search(question)
        if not phone_match:
            return {
                "assistant": "customer",
                "intent": "order_collecting_phone",
                "answer": (
                    f"Numéro invalide. Veuillez saisir un numéro d'appel valide "
                    f"ou répondre 'même' pour utiliser {customer.phone}."
                ),
                "data": {"session_id": active_session.id, "state": "collecting_phone"},
                "suggestions": ["Même numéro", "Annuler"],
            }
        draft["contact_phone"] = normalize_phone(phone_match.group(0))
        return _advance_order_draft(db, active_session, draft, customer, channel)

    # Étape 2 : collecte du mode de réception (retrait ou livraison + zone)
    if active_session is not None and active_session.state == "collecting_delivery" and customer is not None:
        draft = json.loads(active_session.draft_json)

        if "retrait" in norm or "atelier" in norm:
            draft["reception_mode"] = "retrait"
            draft["delivery_fee"] = "0.00"
            return _advance_order_draft(db, active_session, draft, customer, channel)

        if "livraison" in norm or "livrer" in norm:
            zones = list(db.scalars(select(DeliveryZone).where(DeliveryZone.is_active.is_(True))).all())
            matched_zone = next((z for z in zones if _normalize(z.name) in norm), None)
            fee = matched_zone.fee if matched_zone else Decimal("0.00")

            draft["reception_mode"] = "livraison"
            draft["zone_id"] = matched_zone.id if matched_zone else None
            draft["zone_name"] = matched_zone.name if matched_zone else None
            draft["delivery_fee"] = str(fee)
            if _has_explicit_address(norm):
                draft["address"] = question.strip()
            else:
                draft["address"] = None

            return _advance_order_draft(db, active_session, draft, customer, channel)

        return {
            "assistant": "customer",
            "intent": "order_collecting_delivery",
            "answer": "Souhaitez-vous un retrait à l'atelier ou une livraison (précisez votre zone) ?",
            "data": {"session_id": active_session.id, "state": "collecting_delivery"},
            "suggestions": ["Retrait à l'atelier", "Livraison"],
        }

    # Étape 1 : détection d'une nouvelle intention de commande (hors demandes d'escalade, paiement, avis ou annulation)
    non_order_markers = ("humain", "conseiller", "service client", "reclamation", "parler a", "payer", "avis", "parrainage", "annuler ma commande")
    if any(m in norm for m in non_order_markers):
        return None

    order_verbs = ("commander", "je veux", "je voudrais", "achete", "prendre", "passe une commande", "passer commande")
    if not any(v in norm for v in order_verbs):
        return None

    if customer is None:
        return {
            "assistant": "customer",
            "intent": "order_auth_required",
            "answer": "Pour passer une commande par discussion, veuillez d'abord vous connecter à votre compte client.",
            "data": {"requires_login": True},
            "suggestions": ["Quels sont vos produits disponibles ?"],
        }

    product = _find_matching_product(db, norm)
    if product is None:
        return {
            "assistant": "customer",
            "intent": "order_product_not_found",
            "answer": "Je n'ai pas identifié le produit souhaité. Indiquez le nom exact du produit et la quantité désirée.",
            "data": {},
            "suggestions": ["Quels sont vos produits disponibles ?"],
        }

    quantity = _extract_quantity(norm) or 1
    subtotal = (product.base_price * Decimal(quantity)).quantize(Decimal("0.01"))
    draft = {
        "items": [{"product_id": product.id, "product_name": product.name, "quantity": quantity}],
        "summary": f"{quantity}x {product.name}",
        "subtotal": str(subtotal),
    }

    session = AssistantSession(
        customer_id=customer.id,
        channel=channel,
        state="collecting_delivery",
        draft_json=json.dumps(draft),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
    )
    db.add(session)
    db.commit()
    db.refresh(session)

    return {
        "assistant": "customer",
        "intent": "order_collecting_delivery",
        "answer": (
            f"J'ai préparé {quantity}x {product.name} ({float(subtotal):.0f} FCFA). "
            "Souhaitez-vous un retrait à l'atelier ou une livraison ?"
        ),
        "data": {"session_id": session.id, "state": "collecting_delivery", "subtotal": float(subtotal)},
        "suggestions": ["Retrait à l'atelier", "Livraison", "Annuler"],
    }


def _staff_has_role(staff: User, *allowed: str) -> bool:
    """Vérifie si l'utilisateur personnel possède admin ou l'un des rôles demandés."""
    roles = staff.role_codes
    return "admin" in roles or bool(roles & set(allowed))


def try_propose_staff_action(
    db: Session,
    question: str,
    staff: User,
) -> dict[str, Any] | None:
    """Détecte une demande d'écriture du personnel et crée une action en attente de confirmation."""
    norm = _normalize(question)

    # 1. Changement de statut de commande (ex. "Passe la commande CMD-... en prete")
    ref_match = ORDER_REF_RE.search(question)
    if ref_match and any(w in norm for w in ("passe", "statut", "met", "change", "confirme", "annule")):
        if not _staff_has_role(staff, "commercial", "production"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas de modifier le statut d'une commande.",
                "data": {"authorized": False},
                "suggestions": [],
            }
        order_ref = ref_match.group(0).upper()
        order = db.scalar(select(Order).where(Order.reference == order_ref))
        if order is None:
            return {
                "assistant": "staff",
                "intent": "action_target_not_found",
                "answer": f"Commande {order_ref} introuvable.",
                "data": {},
                "suggestions": [],
            }

        status_map = {
            "confirmee": OrderStatus.CONFIRMED,
            "attente": OrderStatus.PENDING_PRODUCTION,
            "preparation": OrderStatus.IN_PREPARATION,
            "prete": OrderStatus.READY,
            "livraison": OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP,
            "livree": OrderStatus.DELIVERED_OR_PICKED_UP,
            "retiree": OrderStatus.DELIVERED_OR_PICKED_UP,
            "terminee": OrderStatus.COMPLETED,
            "annulee": OrderStatus.CANCELLED,
            "refusee": OrderStatus.REFUSED,
        }
        target_status = next((st for kw, st in status_map.items() if kw in norm), None)
        if target_status is None:
            return {
                "assistant": "staff",
                "intent": "action_clarification_needed",
                "answer": "Précisez le nouveau statut souhaité (confirmee, en_preparation, prete, terminee, annulee).",
                "data": {},
                "suggestions": [],
            }

        summary = f"Passer la commande {order.reference} de '{order.status.value}' vers '{target_status.value}'"
        action = AssistantPendingAction(
            user_id=staff.id,
            action_type="update_order_status",
            summary=summary,
            payload_json=json.dumps({"order_id": order.id, "new_status": target_status.value}),
            status=PendingActionStatus.PENDING,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
        db.add(action)
        db.commit()
        db.refresh(action)
        return {
            "assistant": "staff",
            "intent": "action_proposed",
            "answer": f"Action proposée : {summary}. Confirmez-la pour l'exécuter.",
            "data": {"action_id": action.id, "action_type": action.action_type, "summary": summary, "requires_confirmation": True},
            "suggestions": [],
        }

    # 2. Mouvement de stock (ex. "Ajoute 10 kg de farine en stock" / "Retire 2 kg de beurre du stock")
    if "stock" in norm and any(w in norm for w in ("ajoute", "entree", "retire", "sortie", "perte")):
        if not _staff_has_role(staff, "stocks_finances", "production"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas d'enregistrer un mouvement de stock.",
                "data": {"authorized": False},
                "suggestions": [],
            }
        qty_match = NUMBER_RE.search(norm)
        ingredients = list(db.scalars(select(Ingredient)).all())
        matched_ing = next((i for i in ingredients if _normalize(i.name) in norm), None)
        if matched_ing is None or qty_match is None:
            return {
                "assistant": "staff",
                "intent": "action_clarification_needed",
                "answer": "Précisez l'ingrédient exact et la quantité pour le mouvement de stock.",
                "data": {},
                "suggestions": [],
            }

        qty_str = qty_match.group(1).replace(",", ".")
        if "perte" in norm:
            mv_type = StockMovementType.WASTE
        elif "retire" in norm or "sortie" in norm:
            mv_type = StockMovementType.OUT
        else:
            mv_type = StockMovementType.IN

        summary = f"Mouvement de stock ({mv_type.value}) : {qty_str} {matched_ing.unit} de {matched_ing.name}"
        action = AssistantPendingAction(
            user_id=staff.id,
            action_type="stock_movement",
            summary=summary,
            payload_json=json.dumps(
                {"ingredient_id": matched_ing.id, "movement_type": mv_type.value, "quantity": qty_str}
            ),
            status=PendingActionStatus.PENDING,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
        db.add(action)
        db.commit()
        db.refresh(action)
        return {
            "assistant": "staff",
            "intent": "action_proposed",
            "answer": f"Action proposée : {summary}. Confirmez-la pour l'exécuter.",
            "data": {"action_id": action.id, "action_type": action.action_type, "summary": summary, "requires_confirmation": True},
            "suggestions": [],
        }

    # 3. Modification du prix d'un produit (ex. "Change le prix du Fraisier à 18000")
    if "prix" in norm and any(w in norm for w in ("change", "modifie", "met", "passe")):
        if not _staff_has_role(staff, "admin"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Seul un administrateur peut modifier le prix d'un produit.",
                "data": {"authorized": False},
                "suggestions": [],
            }
        products = list(db.scalars(select(Product).where(Product.is_active.is_(True))).all())
        matched_prod = next((p for p in products if _normalize(p.name) in norm), None)
        nums = NUMBER_RE.findall(norm)
        if matched_prod is None or not nums:
            return {
                "assistant": "staff",
                "intent": "action_clarification_needed",
                "answer": "Précisez le nom exact du produit et le nouveau prix en FCFA.",
                "data": {},
                "suggestions": [],
            }
        new_price_str = nums[-1].replace(",", ".")
        if Decimal(new_price_str) <= Decimal("0.00"):
            return {
                "assistant": "staff",
                "intent": "action_validation_error",
                "answer": "Le nouveau prix doit être strictement supérieur à 0 FCFA.",
                "data": {},
                "suggestions": [],
            }
        summary = f"Modifier le prix de {matched_prod.name} de {float(matched_prod.base_price):.0f} à {new_price_str} FCFA"
        action = AssistantPendingAction(
            user_id=staff.id,
            action_type="update_product_price",
            summary=summary,
            payload_json=json.dumps({"product_id": matched_prod.id, "new_price": new_price_str}),
            status=PendingActionStatus.PENDING,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
        db.add(action)
        db.commit()
        db.refresh(action)
        return {
            "assistant": "staff",
            "intent": "action_proposed",
            "answer": f"Action proposée : {summary}. Confirmez-la pour l'exécuter.",
            "data": {"action_id": action.id, "action_type": action.action_type, "summary": summary, "requires_confirmation": True},
            "suggestions": [],
        }

    return None


def confirm_staff_action(db: Session, action_id: int, staff: User) -> dict[str, Any]:
    """Exécute une action en attente après validation explicite de son auteur."""
    action = db.get(AssistantPendingAction, action_id)
    if action is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Action introuvable")
    if action.user_id != staff.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Seul l'auteur de la demande peut confirmer cette action",
        )
    if action.status != PendingActionStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cette action ne peut plus être confirmée (statut : {action.status.value})",
        )
    if _ensure_aware(action.expires_at) < datetime.now(timezone.utc):
        action.status = PendingActionStatus.EXPIRED
        db.commit()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cette action a expiré")

    payload = json.loads(action.payload_json)
    result_details: dict[str, Any] = {}

    # Revérification stricte des rôles RBAC au moment de l'exécution (protection TOCTOU)
    required_roles_by_action: dict[str, tuple[str, ...]] = {
        "update_order_status": ("commercial", "production"),
        "stock_movement": ("stocks_finances", "production"),
        "update_product_price": ("admin",),
    }
    required_roles = required_roles_by_action.get(action.action_type)
    if required_roles is not None and not _staff_has_role(staff, *required_roles):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Vos permissions actuelles ne permettent plus d'exécuter cette action",
        )

    if action.action_type == "update_order_status":
        order = order_service.transition_order_status(
            db=db,
            order_id=int(payload["order_id"]),
            new_status=OrderStatus(payload["new_status"]),
            staff_user_id=staff.id,
        )
        result_details = {"order_id": order.id, "reference": order.reference, "status": order.status.value}
    elif action.action_type == "stock_movement":
        mv = inventory_service.apply_stock_movement(
            db=db,
            payload=StockMovementCreate(
                ingredient_id=int(payload["ingredient_id"]),
                movement_type=StockMovementType(payload["movement_type"]),
                quantity=Decimal(str(payload["quantity"])),
                reason="Saisie via assistant personnel",
            ),
            staff_user_id=staff.id,
        )
        result_details = {"movement_id": mv.id, "ingredient_id": mv.ingredient_id, "quantity": float(mv.quantity)}
    elif action.action_type == "update_product_price":
        product = db.get(Product, int(payload["product_id"]))
        if product is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")
        old_price = product.base_price
        product.base_price = Decimal(str(payload["new_price"])).quantize(Decimal("0.01"))
        db.add(
            AuditLog(
                user_id=staff.id,
                action="assistant_update_product_price",
                entity_type="product",
                entity_id=str(product.id),
                details=f"{old_price} vers {product.base_price}",
            )
        )
        result_details = {"product_id": product.id, "base_price": float(product.base_price)}
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Type d'action non supporté")

    action.status = PendingActionStatus.CONFIRMED
    db.commit()
    return {
        "action_id": action.id,
        "status": action.status.value,
        "summary": action.summary,
        "result": result_details,
    }


def cancel_staff_action(db: Session, action_id: int, staff: User) -> dict[str, Any]:
    """Annule une action en attente proposée par l'assistant interne."""
    action = db.get(AssistantPendingAction, action_id)
    if action is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Action introuvable")
    if action.user_id != staff.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Seul l'auteur de la demande peut annuler cette action",
        )
    if action.status != PendingActionStatus.PENDING:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Action déjà traitée")
    action.status = PendingActionStatus.CANCELLED
    db.commit()
    return {"action_id": action.id, "status": action.status.value}


def purge_expired_assistant_records(db: Session) -> dict[str, int]:
    """Supprime les sessions conversationnelles et actions en attente expirées."""
    from sqlalchemy import CursorResult, delete
    from typing import cast

    now = datetime.now(timezone.utc)
    res_sessions = cast(
        CursorResult[Any],
        db.execute(delete(AssistantSession).where(AssistantSession.expires_at < now)),
    )
    res_actions = cast(
        CursorResult[Any],
        db.execute(delete(AssistantPendingAction).where(AssistantPendingAction.expires_at < now)),
    )
    db.commit()
    return {
        "purged_sessions": int(res_sessions.rowcount or 0),
        "purged_actions": int(res_actions.rowcount or 0),
    }

