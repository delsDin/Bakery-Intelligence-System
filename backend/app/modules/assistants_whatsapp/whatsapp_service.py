"""Service d'automatisation WhatsApp Cloud API (entrées et sorties).

Gère la vérification de signature HMAC des webhooks Meta, la liaison ou
création automatique des fiches clients à partir du numéro WhatsApp, le routage
des messages entrants vers l'assistant client conversationnel en canal whatsapp
et la journalisation des messages sortants dans la table notifications.
"""

import hashlib
import hmac
import json
from typing import Any
from urllib import request as url_request

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import normalize_phone
from app.models import Customer, Notification, NotificationChannel
from app.modules.assistants_whatsapp import assistant_service
from app.modules.referrals import service as referral_service


def verify_meta_signature(raw_body: bytes, signature_header: str | None) -> bool:
    """Vérifie la signature HMAC SHA-256 transmise par Meta dans X-Hub-Signature-256.

    Refuse systématiquement (fail closed) en production ou lorsque WhatsApp est
    activé si WHATSAPP_APP_SECRET n'est pas configuré.
    """
    secret = settings.WHATSAPP_APP_SECRET
    if not secret:
        if settings.ENVIRONMENT.lower() == "production" or settings.WHATSAPP_ENABLED:
            return False
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def get_or_create_whatsapp_customer(
    db: Session,
    wa_phone: str,
    contact_name: str | None = None,
) -> Customer:
    """Retrouve ou crée une fiche client à partir d'un numéro WhatsApp normalisé."""
    normalized = normalize_phone(wa_phone)
    if normalized and not normalized.startswith("+"):
        normalized = f"+{normalized}"

    customer = db.scalar(select(Customer).where(Customer.phone == normalized))
    if customer is not None:
        return customer

    parts = (contact_name or "Client WhatsApp").strip().split(maxsplit=1)
    first_name = parts[0][:100]
    last_name = parts[1][:100] if len(parts) > 1 else "WhatsApp"

    customer = Customer(
        first_name=first_name,
        last_name=last_name,
        phone=normalized,
    )
    db.add(customer)
    db.flush()
    referral_service.ensure_customer_referral_code(db, customer)
    db.commit()
    db.refresh(customer)
    return customer


def dispatch_whatsapp_http(phone: str, message: str) -> bool:
    """Effectue l'appel HTTP sortant vers l'API Graph de Meta (à exécuter en tâche de fond)."""
    if not (settings.WHATSAPP_ENABLED and settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID):
        return False
    url = (
        f"https://graph.facebook.com/{settings.WHATSAPP_API_VERSION}/"
        f"{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
    )
    body = json.dumps(
        {
            "messaging_product": "whatsapp",
            "to": phone.lstrip("+"),
            "type": "text",
            "text": {"body": message},
        }
    ).encode("utf-8")
    req = url_request.Request(
        url=url,
        data=body,
        headers={
            "Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with url_request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def send_whatsapp_message(
    db: Session,
    customer: Customer,
    message: str,
    title: str = "Réponse WhatsApp",
    order_id: int | None = None,
    background_tasks: Any = None,
) -> Notification:
    """Planifie l'envoi WhatsApp sans bloquer la boucle asyncio et journalise la notification."""
    is_live = bool(
        settings.WHATSAPP_ENABLED and settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID
    )
    if is_live:
        if background_tasks is not None:
            background_tasks.add_task(dispatch_whatsapp_http, customer.phone, message)
            delivery_status = "en_cours"
        else:
            delivery_status = "envoye" if dispatch_whatsapp_http(customer.phone, message) else "echec"
    else:
        delivery_status = "simule"

    notif = Notification(
        customer_id=customer.id,
        order_id=order_id,
        channel=NotificationChannel.WHATSAPP,
        title=title,
        message=message,
        status=delivery_status,
    )
    db.add(notif)
    db.commit()
    db.refresh(notif)
    return notif


def process_incoming_webhook(
    db: Session,
    payload: dict[str, Any],
    background_tasks: Any = None,
) -> list[dict[str, Any]]:
    """Traite un événement webhook Meta Cloud API et génère les réponses clients."""
    replies: list[dict[str, Any]] = []

    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            contacts = {
                c.get("wa_id"): c.get("profile", {}).get("name")
                for c in value.get("contacts", [])
                if c.get("wa_id")
            }
            for msg in value.get("messages", []):
                if msg.get("type") != "text":
                    continue
                sender_phone = str(msg.get("from", "")).strip()
                text_body = str(msg.get("text", {}).get("body", "")).strip()
                if not sender_phone or not text_body:
                    continue

                customer = get_or_create_whatsapp_customer(
                    db=db,
                    wa_phone=sender_phone,
                    contact_name=contacts.get(sender_phone),
                )
                reply = assistant_service.answer_customer_question(
                    db=db,
                    question=text_body,
                    customer=customer,
                    channel="whatsapp",
                )
                order_id = reply.get("data", {}).get("order_id")
                send_whatsapp_message(
                    db=db,
                    customer=customer,
                    message=reply["answer"],
                    order_id=int(order_id) if order_id is not None else None,
                    background_tasks=background_tasks,
                )
                replies.append(
                    {
                        "customer_id": customer.id,
                        "phone": customer.phone,
                        "intent": reply["intent"],
                        "answer": reply["answer"],
                        "data": reply["data"],
                    }
                )

    return replies

