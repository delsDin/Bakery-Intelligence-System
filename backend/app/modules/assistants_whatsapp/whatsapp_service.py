"""Service d'automatisation WhatsApp Cloud API (entrées, statuts et sorties).

Gère la vérification de signature HMAC des webhooks Meta, la déduplication
idempotente des messages entrants par wamid, le traitement des accusés de
livraison Meta (sent/delivered/read/failed), la liaison client, le routage vers
l'assistant conversationnel et la mise à jour asynchrone des statuts d'envoi.
"""

import hashlib
import hmac
import json
from typing import Any
from urllib import error as url_error
from urllib import request as url_request

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import normalize_phone
from app.models import Customer, Notification, NotificationChannel
from app.modules.assistants_whatsapp import assistant_service
from app.modules.referrals import service as referral_service

META_STATUS_MAP: dict[str, str] = {
    "sent": "envoye",
    "delivered": "livre",
    "read": "lu",
    "failed": "echec",
}

UNSUPPORTED_MEDIA_REPLY = (
    "Merci pour votre message. Pour le moment, notre assistant WhatsApp traite uniquement "
    "les messages texte. Écrivez-nous votre demande ou votre commande en texte."
)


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


def dispatch_whatsapp_http(
    phone: str,
    message: str,
    max_retries: int = 2,
) -> tuple[bool, str | None, str | None]:
    """Effectue l'appel HTTP sortant vers l'API Graph de Meta avec reprise bornée.

    Retourne (succes, wamid_sortant, detail_erreur).
    """
    if not (settings.WHATSAPP_ENABLED and settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID):
        return False, None, "WhatsApp Cloud API non configuré"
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

    last_error: str | None = None
    attempts = max(1, max_retries)
    for _ in range(attempts):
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
                raw = resp.read().decode("utf-8", errors="replace")
                if 200 <= resp.status < 300:
                    wamid: str | None = None
                    try:
                        parsed = json.loads(raw)
                        msgs = parsed.get("messages") or []
                        if msgs and isinstance(msgs[0], dict):
                            wamid = str(msgs[0].get("id")) if msgs[0].get("id") else None
                    except Exception:
                        wamid = None
                    return True, wamid, None
                last_error = f"HTTP {resp.status}"
        except url_error.HTTPError as exc:
            last_error = f"HTTPError {exc.code}"
            if 400 <= exc.code < 500:
                break
        except Exception as exc:
            last_error = str(exc)[:300]

    return False, None, last_error or "Échec d'envoi WhatsApp"


def dispatch_whatsapp_and_update_status(
    notification_id: int,
    phone: str,
    message: str,
    session_factory: Any = SessionLocal,
) -> bool:
    """Exécute l'envoi HTTP en arrière-plan et met à jour le statut final en base."""
    ok, outbound_wamid, err_detail = dispatch_whatsapp_http(phone=phone, message=message)
    with session_factory() as db:
        notif = db.get(Notification, notification_id)
        if notif is not None:
            notif.status = "envoye" if ok else "echec"
            notif.error_detail = err_detail
            if outbound_wamid and not notif.external_message_id:
                existing = db.scalar(
                    select(Notification).where(Notification.external_message_id == outbound_wamid)
                )
                if existing is None:
                    notif.external_message_id = outbound_wamid
            db.commit()
    return ok


def send_whatsapp_message(
    db: Session,
    customer: Customer,
    message: str,
    title: str = "Réponse WhatsApp",
    order_id: int | None = None,
    background_tasks: Any = None,
    external_message_id: str | None = None,
) -> Notification:
    """Planifie l'envoi WhatsApp sans bloquer la boucle asyncio et journalise la notification."""
    is_live = bool(
        settings.WHATSAPP_ENABLED and settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID
    )
    err_detail: str | None = None
    outbound_wamid: str | None = None

    if is_live:
        if background_tasks is not None:
            delivery_status = "en_cours"
        else:
            ok, outbound_wamid, err_detail = dispatch_whatsapp_http(customer.phone, message)
            delivery_status = "envoye" if ok else "echec"
    else:
        delivery_status = "simule"

    final_ext_id = external_message_id or outbound_wamid
    notif = Notification(
        customer_id=customer.id,
        order_id=order_id,
        channel=NotificationChannel.WHATSAPP,
        title=title,
        message=message,
        status=delivery_status,
        external_message_id=final_ext_id,
        error_detail=err_detail,
    )
    db.add(notif)
    db.commit()
    db.refresh(notif)

    if is_live and background_tasks is not None:
        bind = db.get_bind()
        session_factory = sessionmaker(autocommit=False, autoflush=False, bind=bind)
        background_tasks.add_task(
            dispatch_whatsapp_and_update_status,
            notif.id,
            customer.phone,
            message,
            session_factory,
        )

    return notif


def _process_delivery_statuses(db: Session, statuses: list[dict[str, Any]]) -> int:
    """Met à jour les notifications locales selon les accusés de livraison Meta."""
    updated = 0
    for st in statuses:
        msg_id = str(st.get("id", "")).strip()
        raw_status = str(st.get("status", "")).strip().lower()
        if not msg_id or raw_status not in META_STATUS_MAP:
            continue
        notif = db.scalar(select(Notification).where(Notification.external_message_id == msg_id))
        if notif is None:
            continue
        notif.status = META_STATUS_MAP[raw_status]
        errors = st.get("errors") or []
        if errors:
            notif.error_detail = json.dumps(errors, ensure_ascii=False)[:1000]
        updated += 1
    if updated > 0:
        db.commit()
    return updated


def process_incoming_webhook(
    db: Session,
    payload: dict[str, Any],
    background_tasks: Any = None,
) -> list[dict[str, Any]]:
    """Traite un événement webhook Meta Cloud API (messages entrants et statuts de livraison)."""
    replies: list[dict[str, Any]] = []

    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})

            statuses = value.get("statuses") or []
            if statuses:
                _process_delivery_statuses(db, statuses)

            contacts = {
                c.get("wa_id"): c.get("profile", {}).get("name")
                for c in value.get("contacts", [])
                if c.get("wa_id")
            }
            for msg in value.get("messages", []):
                sender_phone = str(msg.get("from", "")).strip()
                if not sender_phone:
                    continue

                incoming_wamid = str(msg.get("id", "")).strip()
                dedup_key = f"in:{incoming_wamid}" if incoming_wamid else None
                if dedup_key is not None:
                    already_processed = db.scalar(
                        select(Notification.id).where(Notification.external_message_id == dedup_key)
                    )
                    if already_processed is not None:
                        continue

                customer = get_or_create_whatsapp_customer(
                    db=db,
                    wa_phone=sender_phone,
                    contact_name=contacts.get(sender_phone),
                )

                if msg.get("type") != "text":
                    send_whatsapp_message(
                        db=db,
                        customer=customer,
                        message=UNSUPPORTED_MEDIA_REPLY,
                        title="Format WhatsApp non supporté",
                        background_tasks=background_tasks,
                        external_message_id=dedup_key,
                    )
                    replies.append(
                        {
                            "customer_id": customer.id,
                            "phone": customer.phone,
                            "intent": "unsupported_media",
                            "answer": UNSUPPORTED_MEDIA_REPLY,
                            "data": {"message_type": msg.get("type")},
                        }
                    )
                    continue

                text_body = str(msg.get("text", {}).get("body", "")).strip()
                if not text_body:
                    continue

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
                    external_message_id=dedup_key,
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
