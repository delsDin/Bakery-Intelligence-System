"""Service de mémoire long terme par client et d'historique conversationnel persistant.

Stocke :
- Les messages échangés dans la table dédiée assistant_conversation_messages
  (consultable par le personnel et soumise à la purge RGPD).
- Le profil mémorisé du client dans Customer.preferences (JSON structuré :
  allergies, produits favoris, dates importantes, ton préféré, notes).
"""

import json
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import (
    AssistantConversationMessage,
    Customer,
    CustomerAddress,
    Order,
    OrderStatus,
)

ALLOWED_PREFERENCE_CATEGORIES: tuple[str, ...] = (
    "allergy",
    "favorite_product",
    "important_date",
    "tone",
    "note",
)

CATEGORY_LABELS_FR: dict[str, str] = {
    "allergy": "Allergies / restrictions",
    "favorite_product": "Produits appréciés",
    "important_date": "Dates importantes",
    "tone": "Préférence d'échange",
    "note": "Notes",
}


def load_customer_preferences(customer: Customer) -> dict[str, list[str]]:
    """Charge le profil structuré depuis Customer.preferences (JSON ou texte libre existant)."""
    raw = (customer.preferences or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            cleaned: dict[str, list[str]] = {}
            for k, v in parsed.items():
                if k in ALLOWED_PREFERENCE_CATEGORIES and isinstance(v, list):
                    vals = [str(item).strip() for item in v if str(item).strip()]
                    if vals:
                        cleaned[k] = vals if k == "allergy" else vals[:8]
            return cleaned
    except Exception:
        pass
    return {"note": [raw[:180]]}


def remember_customer_preference(
    db: Session,
    *,
    customer: Customer,
    category: str,
    value: str,
) -> dict[str, list[str]]:
    """Mémorise une préférence validée dans le profil persistant du client."""
    cat = category.strip().lower()
    if cat not in ALLOWED_PREFERENCE_CATEGORIES:
        cat = "note"
    cleaned_val = " ".join(value.strip().split())[:180]
    if not cleaned_val:
        return load_customer_preferences(customer)

    prefs = load_customer_preferences(customer)
    existing = prefs.get(cat, [])
    if not any(item.lower() == cleaned_val.lower() for item in existing):
        existing.append(cleaned_val)
    prefs[cat] = existing if cat == "allergy" else existing[-8:]
    customer.preferences = json.dumps(prefs, ensure_ascii=False)
    db.commit()
    return prefs


def record_ordered_products_in_memory(
    db: Session,
    *,
    customer: Customer,
    product_names: list[str],
) -> None:
    """Met à jour les produits favoris mémorisés du client après une commande confirmée."""
    if not product_names:
        return
    prefs = load_customer_preferences(customer)
    favs = prefs.get("favorite_product", [])
    for name in product_names:
        cleaned = name.strip()[:120]
        if cleaned and not any(f.lower() == cleaned.lower() for f in favs):
            favs.append(cleaned)
    if favs:
        prefs["favorite_product"] = favs[-8:]
        customer.preferences = json.dumps(prefs, ensure_ascii=False)


def build_customer_memory_summary(db: Session, customer: Customer) -> str:
    """Construit une synthèse concise du profil client pour le prompt système."""
    orders_count = int(
        db.scalar(
            select(func.count(Order.id)).where(
                Order.customer_id == customer.id,
                Order.status.notin_((OrderStatus.CANCELLED, OrderStatus.REFUSED)),
            )
        )
        or 0
    )
    parts: list[str] = []
    if orders_count > 0:
        parts.append(f"Client connu ({orders_count} commande(s) passée(s))")
    else:
        parts.append("Nouveau client")

    default_addr = db.scalar(
        select(CustomerAddress)
        .where(CustomerAddress.customer_id == customer.id)
        .order_by(CustomerAddress.is_default.desc(), CustomerAddress.id.desc())
    )
    if default_addr is not None:
        parts.append(f"adresse habituelle : {default_addr.street}")

    prefs = load_customer_preferences(customer)
    for cat in ALLOWED_PREFERENCE_CATEGORIES:
        vals = prefs.get(cat)
        if vals:
            label = CATEGORY_LABELS_FR.get(cat, cat)
            shown = vals if cat == "allergy" else vals[:4]
            parts.append(f"{label} : {', '.join(shown)}")

    return " | ".join(parts)


def get_recent_messages(
    db: Session,
    *,
    customer_id: int,
    channel: str = "whatsapp",
    limit: int = 10,
) -> list[dict[str, str]]:
    """Retourne les N derniers messages persistés pour un client et un canal."""
    rows = list(
        db.scalars(
            select(AssistantConversationMessage)
            .where(
                AssistantConversationMessage.customer_id == customer_id,
                AssistantConversationMessage.channel == channel,
            )
            .order_by(AssistantConversationMessage.id.desc())
            .limit(max(1, limit))
        ).all()
    )
    rows.reverse()
    return [{"role": r.role, "content": r.content} for r in rows]


def append_message_turn(
    db: Session,
    *,
    customer_id: int,
    user_message: str,
    assistant_reply: str,
    channel: str = "whatsapp",
) -> None:
    """Enregistre un tour complet (client + réponse) dans assistant_conversation_messages."""
    db.add(
        AssistantConversationMessage(
            customer_id=customer_id,
            channel=channel,
            role="user",
            content=user_message.strip()[:1000],
        )
    )
    db.add(
        AssistantConversationMessage(
            customer_id=customer_id,
            channel=channel,
            role="assistant",
            content=assistant_reply.strip()[:1500],
        )
    )
    db.commit()


def list_conversation_messages(
    db: Session,
    *,
    customer_id: int,
    channel: str | None = None,
    skip: int = 0,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Liste l'historique conversationnel d'un client pour consultation par le personnel."""
    stmt = select(AssistantConversationMessage).where(
        AssistantConversationMessage.customer_id == customer_id
    )
    if channel:
        stmt = stmt.where(AssistantConversationMessage.channel == channel)
    rows = list(
        db.scalars(
            stmt.order_by(AssistantConversationMessage.id.desc()).offset(skip).limit(limit)
        ).all()
    )
    return [
        {
            "id": r.id,
            "customer_id": r.customer_id,
            "channel": r.channel,
            "role": r.role,
            "content": r.content,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


def erase_customer_assistant_memory(db: Session, *, customer_id: int) -> dict[str, Any]:
    """Efface l'historique de conversation, sessions brouillons, adresses, handoffs et préférences d'un client (RGPD)."""
    from app.models import AssistantHumanHandoff, AssistantSession, WhatsAppInboundMessage

    res = db.execute(
        delete(AssistantConversationMessage).where(
            AssistantConversationMessage.customer_id == customer_id
        )
    )
    deleted_messages = int(getattr(res, "rowcount", 0) or 0)
    sess_res = db.execute(
        delete(AssistantSession).where(AssistantSession.customer_id == customer_id)
    )
    deleted_sessions = int(getattr(sess_res, "rowcount", 0) or 0)
    addr_res = db.execute(
        delete(CustomerAddress).where(CustomerAddress.customer_id == customer_id)
    )
    deleted_addresses = int(getattr(addr_res, "rowcount", 0) or 0)
    db.execute(delete(AssistantHumanHandoff).where(AssistantHumanHandoff.customer_id == customer_id))
    db.execute(delete(WhatsAppInboundMessage).where(WhatsAppInboundMessage.customer_id == customer_id))
    customer = db.get(Customer, customer_id)
    preferences_cleared = False
    if customer is not None and customer.preferences is not None:
        customer.preferences = None
        preferences_cleared = True
    db.commit()
    return {
        "customer_id": customer_id,
        "deleted_messages": deleted_messages,
        "deleted_sessions": deleted_sessions,
        "deleted_addresses": deleted_addresses,
        "preferences_cleared": preferences_cleared,
    }


def purge_old_conversation_messages(db: Session, *, retention_days: int = 90) -> int:
    """Supprime les messages de conversation plus anciens que retention_days (politique RGPD)."""
    from datetime import datetime, timedelta, timezone

    cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, retention_days))
    res = db.execute(
        delete(AssistantConversationMessage).where(
            AssistantConversationMessage.created_at < cutoff
        )
    )
    db.commit()
    return int(getattr(res, "rowcount", 0) or 0)

