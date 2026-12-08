"""Service d'automatisation WhatsApp Cloud API (entrées, statuts et sorties).

Gère la vérification de signature HMAC des webhooks Meta, la déduplication
idempotente des messages entrants par wamid, le traitement des accusés de
livraison Meta (sent/delivered/read/failed), la liaison client, le routage vers
l'assistant conversationnel et la mise à jour asynchrone des statuts d'envoi.
"""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import re
import threading
import time
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.http_client import post_json
from app.core.permissions import permission_registry
from app.core.security import normalize_phone
from app.models import (
    AssistantSession,
    Customer,
    Notification,
    NotificationChannel,
    User,
    WhatsAppInboundMessage,
)
from app.modules.assistants_whatsapp import (
    actions_service,
    assistant_service,
    escalation_service,
    llm_orchestrator,
    media_service,
    staff_commands_service,
)
from app.modules.assistants_whatsapp.permissions import ASSISTANT_STAFF_USE
from app.modules.referrals import service as referral_service

META_STATUS_MAP: dict[str, str] = {
    "sent": "envoye",
    "delivered": "livre",
    "read": "lu",
    "failed": "echec",
}

UNSUPPORTED_MEDIA_REPLY = (
    "Merci pour votre message. Notre assistant WhatsApp traite les messages texte, "
    "les notes vocales, les photos et les localisations GPS. "
    "Écrivez-nous votre demande ou votre commande en texte."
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


def _extract_meta_wamid(parsed: dict[str, Any] | None) -> str | None:
    """Extrait l'identifiant wamid d'une réponse Meta Graph API."""
    if not parsed:
        return None
    msgs = parsed.get("messages") or []
    if msgs and isinstance(msgs[0], dict) and msgs[0].get("id"):
        return str(msgs[0]["id"])
    return None


def _is_meta_outside_24h_error(parsed: dict[str, Any] | None) -> bool:
    """Détecte l'erreur Meta 131047 (message texte libre hors fenêtre de session 24 h)."""
    if not parsed:
        return False
    err = parsed.get("error")
    if isinstance(err, dict):
        return str(err.get("code", "")) == "131047"
    return False


def build_whatsapp_template_payload(
    phone: str,
    template_name: str,
    body_params: list[str],
    language_code: str | None = None,
) -> dict[str, Any]:
    """Construit une charge utile Meta Graph API pour un template approuvé."""
    lang = (language_code or settings.WHATSAPP_DEFAULT_LANGUAGE or "fr").strip()
    components: list[dict[str, Any]] = []
    if body_params:
        components.append(
            {
                "type": "body",
                "parameters": [{"type": "text", "text": str(param)[:1024]} for param in body_params],
            }
        )
    template_obj: dict[str, Any] = {
        "name": template_name.strip(),
        "language": {"code": lang},
    }
    if components:
        template_obj["components"] = components
    return {
        "messaging_product": "whatsapp",
        "to": phone.lstrip("+"),
        "type": "template",
        "template": template_obj,
    }


def has_recent_whatsapp_session(
    db: Session,
    customer_id: int | None,
    window_hours: int = 24,
) -> bool:
    """Vérifie si le client dispose d'une session WhatsApp active dans les dernières 24 h."""
    if customer_id is None:
        return False
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    recent = db.scalar(
        select(AssistantSession.id)
        .where(
            AssistantSession.customer_id == customer_id,
            AssistantSession.channel == "whatsapp",
            AssistantSession.updated_at >= cutoff,
        )
        .limit(1)
    )
    return recent is not None


def dispatch_whatsapp_template_http(
    phone: str,
    template_name: str,
    body_params: list[str],
    language_code: str | None = None,
    max_retries: int = 2,
) -> tuple[bool, str | None, str | None]:
    """Envoie un message template approuvé Meta (utilisable hors fenêtre 24 h)."""
    if not (settings.WHATSAPP_ENABLED and settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID):
        return False, None, "WhatsApp Cloud API non configuré"
    url = (
        f"https://graph.facebook.com/{settings.WHATSAPP_API_VERSION}/"
        f"{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
    )
    payload = build_whatsapp_template_payload(
        phone=phone,
        template_name=template_name,
        body_params=body_params,
        language_code=language_code,
    )
    ok, status_code, parsed, err = post_json(
        url,
        payload=payload,
        headers={"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"},
        timeout_seconds=10.0,
        max_retries=max_retries,
    )
    if ok:
        return True, _extract_meta_wamid(parsed), None
    return False, None, err or "Échec d'envoi template WhatsApp"


def _format_whatsapp_text(message: str, max_len: int = 4090) -> str:
    """Adapte le formatage Markdown en syntaxe WhatsApp (*gras*) et borne la taille à 4096 caractères."""
    formatted = re.sub(r"\*\*(.+?)\*\*", r"*\1*", message)
    if len(formatted) > max_len:
        return formatted[: max_len - 3].rstrip() + "..."
    return formatted


def mark_whatsapp_message_read(incoming_wamid: str | None) -> bool:
    """Marque un message client comme lu (double coche bleue) sur Meta Cloud API au moment de répondre."""
    raw = (incoming_wamid or "").strip()
    if raw.startswith("in:"):
        raw = raw[3:].strip()
    if not raw or not (
        settings.WHATSAPP_ENABLED and settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID
    ):
        return False
    url = (
        f"https://graph.facebook.com/{settings.WHATSAPP_API_VERSION}/"
        f"{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
    )
    ok, _sc, _parsed, _err = post_json(
        url,
        payload={
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": raw,
        },
        headers={"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"},
        timeout_seconds=5.0,
        max_retries=0,
    )
    return ok


def build_whatsapp_interactive_buttons_payload(
    phone: str,
    body_text: str,
    buttons: list[str],
) -> dict[str, Any] | None:
    """Construit une charge utile Meta 'interactive' (max 3 boutons uniques, titre <= 20 caractères)."""
    cleaned: list[str] = []
    seen_lower: set[str] = set()
    for b in buttons:
        if not isinstance(b, str):
            continue
        title = b.strip()
        low = title.lower()
        if 1 <= len(title) <= 20 and low not in seen_lower:
            seen_lower.add(low)
            cleaned.append(title)
    if not cleaned or len(cleaned) > 3:
        return None
    formatted_body = _format_whatsapp_text(body_text, max_len=1024)
    return {
        "messaging_product": "whatsapp",
        "to": phone.lstrip("+"),
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": formatted_body},
            "action": {
                "buttons": [
                    {
                        "type": "reply",
                        "reply": {"id": f"btn_{idx + 1}", "title": title},
                    }
                    for idx, title in enumerate(cleaned)
                ]
            },
        },
    }


def dispatch_whatsapp_http(
    phone: str,
    message: str,
    max_retries: int = 2,
    fallback_template: str | None = None,
    template_params: list[str] | None = None,
    buttons: list[str] | None = None,
    mark_read_wamid: str | None = None,
) -> tuple[bool, str | None, str | None]:
    """Effectue l'appel HTTP sortant vers l'API Graph de Meta avec reprise bornée.

    Marque le message client comme lu uniquement lorsqu'on est prêt à envoyer la réponse,
    envoie des boutons interactifs natifs si fournis et valides (1 à 3 boutons <= 20 chars),
    et bascule sur un template approuvé si Meta renvoie l'erreur 131047 (hors fenêtre 24 h).
    """
    if not (settings.WHATSAPP_ENABLED and settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID):
        return False, None, "WhatsApp Cloud API non configuré"
    if mark_read_wamid:
        mark_whatsapp_message_read(mark_read_wamid)
    url = (
        f"https://graph.facebook.com/{settings.WHATSAPP_API_VERSION}/"
        f"{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
    )
    formatted_message = _format_whatsapp_text(message)
    interactive_payload = (
        build_whatsapp_interactive_buttons_payload(phone, formatted_message, buttons)
        if buttons and len(formatted_message) <= 1024
        else None
    )
    payload = interactive_payload or {
        "messaging_product": "whatsapp",
        "to": phone.lstrip("+"),
        "type": "text",
        "text": {"body": formatted_message},
    }
    ok, status_code, parsed, err = post_json(
        url,
        payload=payload,
        headers={"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"},
        timeout_seconds=10.0,
        max_retries=max_retries,
    )
    if ok:
        return True, _extract_meta_wamid(parsed), None

    # Si un payload interactif est rejeté (ex. HTTP 400), repli immédiat en message texte simple
    if interactive_payload is not None and status_code == 400 and not _is_meta_outside_24h_error(parsed):
        text_payload = {
            "messaging_product": "whatsapp",
            "to": phone.lstrip("+"),
            "type": "text",
            "text": {"body": formatted_message},
        }
        ok2, _sc2, parsed2, err2 = post_json(
            url,
            payload=text_payload,
            headers={"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"},
            timeout_seconds=10.0,
            max_retries=max_retries,
        )
        if ok2:
            return True, _extract_meta_wamid(parsed2), None
        parsed, err = parsed2, err2

    resolved_template = (fallback_template or settings.WHATSAPP_TEMPLATE_ORDER_UPDATE).strip()
    if resolved_template and _is_meta_outside_24h_error(parsed):
        params = template_params if template_params is not None else [formatted_message]
        return dispatch_whatsapp_template_http(
            phone=phone,
            template_name=resolved_template,
            body_params=params,
            max_retries=max_retries,
        )

    return False, None, err or "Échec d'envoi WhatsApp"


def dispatch_whatsapp_and_update_status(
    notification_id: int,
    phone: str,
    message: str,
    session_factory: Any = SessionLocal,
    buttons: list[str] | None = None,
    mark_read_wamid: str | None = None,
) -> bool:
    """Exécute l'envoi HTTP en arrière-plan et met à jour le statut final en base."""
    kwargs: dict[str, Any] = {}
    if buttons is not None:
        kwargs["buttons"] = buttons
    if mark_read_wamid is not None:
        kwargs["mark_read_wamid"] = mark_read_wamid
    ok, outbound_wamid, err_detail = dispatch_whatsapp_http(
        phone=phone,
        message=message,
        **kwargs,
    )
    with session_factory() as db:
        notif = db.get(Notification, notification_id)
        if notif is not None:
            notif.status = "envoye" if ok else "echec"
            notif.error_detail = err_detail
            if outbound_wamid and (
                not notif.external_message_id or str(notif.external_message_id).startswith("in:")
            ):
                existing = db.scalar(
                    select(Notification).where(Notification.external_message_id == outbound_wamid)
                )
                if existing is None:
                    notif.external_message_id = outbound_wamid
            db.commit()
    return ok


def resolve_public_media_url(image_url: str | None) -> str | None:
    """Construit une URL publique absolue (HTTP/HTTPS) pour une image produit."""
    raw = (image_url or "").strip()
    if not raw:
        return None
    if raw.startswith(("http://", "https://")):
        return raw
    base = settings.PUBLIC_BASE_URL.strip().rstrip("/")
    if not base:
        return None
    path = raw if raw.startswith("/") else f"/{raw}"
    return f"{base}{path}"


def build_whatsapp_image_payload(
    phone: str,
    image_url: str,
    caption: str | None = None,
) -> dict[str, Any]:
    """Construit une charge utile Meta Graph API pour l'envoi d'une image par URL."""
    image_obj: dict[str, Any] = {"link": image_url.strip()}
    if caption and caption.strip():
        image_obj["caption"] = caption.strip()[:1024]
    return {
        "messaging_product": "whatsapp",
        "to": phone.lstrip("+"),
        "type": "image",
        "image": image_obj,
    }


def dispatch_whatsapp_image_http(
    phone: str,
    image_url: str,
    caption: str | None = None,
    max_retries: int = 2,
) -> tuple[bool, str | None, str | None]:
    """Envoie une image produit via WhatsApp Cloud API (type='image')."""
    if not (settings.WHATSAPP_ENABLED and settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID):
        return False, None, "WhatsApp Cloud API non configuré"
    url = (
        f"https://graph.facebook.com/{settings.WHATSAPP_API_VERSION}/"
        f"{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
    )
    payload = build_whatsapp_image_payload(phone=phone, image_url=image_url, caption=caption)
    ok, status_code, parsed, err = post_json(
        url,
        payload=payload,
        headers={"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"},
        timeout_seconds=10.0,
        max_retries=max_retries,
    )
    if ok:
        return True, _extract_meta_wamid(parsed), None
    return False, None, err or "Échec d'envoi image WhatsApp"


def dispatch_whatsapp_image_and_update_status(
    notification_id: int,
    phone: str,
    image_url: str,
    caption: str | None = None,
    session_factory: Any = SessionLocal,
) -> bool:
    """Exécute l'envoi HTTP d'une image en arrière-plan et met à jour la notification."""
    ok, outbound_wamid, err_detail = dispatch_whatsapp_image_http(
        phone=phone,
        image_url=image_url,
        caption=caption,
    )
    with session_factory() as db:
        notif = db.get(Notification, notification_id)
        if notif is not None:
            notif.status = "envoye" if ok else "echec"
            notif.error_detail = err_detail
            if outbound_wamid and (
                not notif.external_message_id or str(notif.external_message_id).startswith("in:")
            ):
                existing = db.scalar(
                    select(Notification).where(Notification.external_message_id == outbound_wamid)
                )
                if existing is None:
                    notif.external_message_id = outbound_wamid
            db.commit()
    return ok


def send_whatsapp_image_message(
    db: Session,
    customer: Customer,
    image_url: str,
    caption: str | None = None,
    title: str = "Photo produit WhatsApp",
    order_id: int | None = None,
    background_tasks: Any = None,
) -> Notification:
    """Planifie l'envoi d'une image WhatsApp et journalise la notification."""
    is_live = bool(
        settings.WHATSAPP_ENABLED and settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID
    )
    err_detail: str | None = None
    outbound_wamid: str | None = None

    if is_live:
        if background_tasks is not None:
            delivery_status = "en_cours"
        else:
            ok, outbound_wamid, err_detail = dispatch_whatsapp_image_http(
                customer.phone,
                image_url,
                caption=caption,
            )
            delivery_status = "envoye" if ok else "echec"
    else:
        delivery_status = "simule"

    msg_summary = f"[IMAGE] {image_url}" + (f" | {caption}" if caption else "")
    notif = Notification(
        customer_id=customer.id,
        order_id=order_id,
        channel=NotificationChannel.WHATSAPP,
        title=title,
        message=msg_summary[:1000],
        status=delivery_status,
        external_message_id=outbound_wamid,
        error_detail=err_detail,
    )
    db.add(notif)
    db.commit()
    db.refresh(notif)

    if is_live and background_tasks is not None:
        bind = db.get_bind()
        session_factory = sessionmaker(autocommit=False, autoflush=False, bind=bind)
        background_tasks.add_task(
            dispatch_whatsapp_image_and_update_status,
            notif.id,
            customer.phone,
            image_url,
            caption,
            session_factory,
        )

    return notif


def send_whatsapp_message(
    db: Session,
    customer: Customer,
    message: str,
    title: str = "Réponse WhatsApp",
    order_id: int | None = None,
    background_tasks: Any = None,
    external_message_id: str | None = None,
    buttons: list[str] | None = None,
) -> Notification:
    """Planifie l'envoi WhatsApp sans bloquer la boucle asyncio et journalise la notification."""
    is_live = bool(
        settings.WHATSAPP_ENABLED and settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID
    )
    err_detail: str | None = None
    outbound_wamid: str | None = None
    mark_read_wamid = external_message_id if (external_message_id or "").startswith("in:") else None

    if is_live:
        if background_tasks is not None:
            delivery_status = "en_cours"
        else:
            ok, outbound_wamid, err_detail = dispatch_whatsapp_http(
                customer.phone,
                message,
                buttons=buttons,
                mark_read_wamid=mark_read_wamid,
            )
            delivery_status = "envoye" if ok else "echec"
    else:
        delivery_status = "simule"

    final_ext_id = outbound_wamid or external_message_id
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
            buttons,
            mark_read_wamid,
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


STAFF_PREFIX_RE = re.compile(r"^[!/](?:staff|atelier)\b\s*(.*)$", re.IGNORECASE | re.DOTALL)
STAFF_ACTION_CMD_RE = re.compile(r"^(confirmer|valider|annuler)\s+#?(\d+)\s*$", re.IGNORECASE)
STAFF_ORDER_START_RE = re.compile(r"^[!/]commande\b\s*(.*)$", re.IGNORECASE | re.DOTALL)
STAFF_ORDER_END_RE = re.compile(r"^[!/](?:fin|quitter)\b", re.IGNORECASE)


def _get_active_staff_ordering_session(db: Session, staff_customer_id: int) -> AssistantSession | None:
    """Retourne la session /commande active (non expirée) d'un membre du personnel."""
    now = datetime.now(timezone.utc)
    sess = db.scalar(
        select(AssistantSession)
        .where(
            AssistantSession.customer_id == staff_customer_id,
            AssistantSession.channel == "staff_ordering",
            AssistantSession.state.in_(("collecting_target_customer", "ordering")),
        )
        .order_by(AssistantSession.id.desc())
    )
    if sess is None:
        return None
    if _ensure_aware(sess.expires_at) < now:
        sess.state = "expired"
        db.commit()
        return None
    return sess


def _handle_staff_ordering_mode(
    db: Session,
    *,
    staff: User,
    staff_customer: Customer,
    text_body: str,
) -> dict[str, Any]:
    """Pilote le mode /commande ouvert à tout le personnel actif (canal atelier, auteur tracé)."""
    now = datetime.now(timezone.utc)
    sess = _get_active_staff_ordering_session(db, staff_customer.id)

    if STAFF_ORDER_END_RE.match(text_body.strip()):
        if sess is not None:
            sess.state = "cancelled"
            db.commit()
        return {
            "assistant": "staff",
            "intent": "staff_ordering_ended",
            "answer": "Mode commande personnel désactivé.",
            "data": {"staff_user_id": staff.id},
        }

    if STAFF_ORDER_START_RE.match(text_body.strip()):
        if sess is not None:
            sess.state = "cancelled"
        new_sess = AssistantSession(
            customer_id=staff_customer.id,
            channel="staff_ordering",
            state="collecting_target_customer",
            draft_json=json.dumps({"staff_user_id": staff.id}),
            expires_at=now + timedelta(minutes=30),
        )
        db.add(new_sess)
        db.commit()
        return {
            "assistant": "staff",
            "intent": "staff_ordering_started",
            "answer": (
                f"Mode commande personnel activé ({staff.full_name}). "
                "Indiquez le numéro de téléphone et le nom du client final "
                "(ex. '+22997112233 Amina Diallo'). Tapez /fin pour quitter."
            ),
            "data": {"staff_user_id": staff.id, "session_id": new_sess.id},
        }

    if sess is None:
        return {
            "assistant": "staff",
            "intent": "staff_ordering_expired",
            "answer": "Votre session /commande a expiré. Tapez '/commande' pour en démarrer une nouvelle.",
            "data": {"staff_user_id": staff.id},
        }
    sess.expires_at = now + timedelta(minutes=30)
    meta = json.loads(sess.draft_json)

    if sess.state == "collecting_target_customer":
        phone_match = actions_service.PHONE_RE.search(text_body)
        if not phone_match:
            return {
                "assistant": "staff",
                "intent": "staff_ordering_collecting_customer",
                "answer": (
                    "Veuillez indiquer le numéro de téléphone et le nom du client final "
                    "(ex. '+22997112233 Amina Diallo'), ou tapez /fin pour quitter."
                ),
                "data": {"staff_user_id": staff.id},
            }
        raw_phone = phone_match.group(0)
        remaining_name = (text_body[: phone_match.start()] + " " + text_body[phone_match.end() :]).strip(" ,:-")
        target_name = remaining_name if len(remaining_name) >= 2 else "Client Atelier"
        target_customer = get_or_create_whatsapp_customer(
            db=db,
            wa_phone=raw_phone,
            contact_name=target_name,
        )
        meta["target_customer_id"] = target_customer.id
        meta["target_customer_name"] = f"{target_customer.first_name} {target_customer.last_name}".strip()
        meta["target_customer_phone"] = target_customer.phone
        sess.draft_json = json.dumps(meta)
        sess.state = "ordering"
        db.commit()
        return {
            "assistant": "staff",
            "intent": "staff_ordering_customer_selected",
            "answer": (
                f"Client sélectionné : {meta['target_customer_name']} ({target_customer.phone}). "
                "Envoyez la commande du client (ex. '2 Tarte Citron'). Tapez /fin pour quitter."
            ),
            "data": {
                "staff_user_id": staff.id,
                "target_customer_id": target_customer.id,
                "target_customer_phone": target_customer.phone,
            },
        }

    # Mode ordering actif : traiter la commande au nom du client final
    target_customer = db.get(Customer, int(meta["target_customer_id"]))
    if target_customer is None:
        sess.state = "collecting_target_customer"
        db.commit()
        return {
            "assistant": "staff",
            "intent": "staff_ordering_collecting_customer",
            "answer": "Client cible introuvable. Indiquez le numéro et le nom du client final.",
            "data": {},
        }

    # Pré-marquer un éventuel brouillon actif du client cible AVANT l'exécution LLM
    pre_sess = actions_service._get_active_customer_session(db, target_customer.id, "whatsapp")
    if pre_sess is not None:
        pre_draft = json.loads(pre_sess.draft_json)
        pre_changed = False
        if pre_draft.get("created_by_user_id") != staff.id:
            pre_draft["created_by_user_id"] = staff.id
            pre_draft["order_channel_override"] = "atelier"
            pre_changed = True
        if not pre_draft.get("recipient_name"):
            pre_draft["recipient_name"] = f"{target_customer.first_name} {target_customer.last_name}".strip()
            pre_changed = True
        if not pre_draft.get("contact_phone"):
            pre_draft["contact_phone"] = target_customer.phone
            pre_changed = True
        if pre_changed:
            pre_sess.draft_json = json.dumps(pre_draft)
            db.commit()

    reply = llm_orchestrator.answer_whatsapp_customer_hybrid(
        db=db,
        question=text_body,
        customer=target_customer,
    )
    if reply is None:
        reply = {
            "assistant": "customer",
            "intent": "assistant_unavailable",
            "answer": "L'assistant IA est actuellement désactivé. Activez-le via '/atelier activer ia' pour saisir une commande.",
            "data": {"engine_used": "disabled"},
        }

    # Injecter created_by_user_id, canal atelier et coordonnées client final dans le brouillon actif
    active_order_sess = actions_service._get_active_customer_session(db, target_customer.id, "whatsapp")
    if active_order_sess is not None:
        draft = json.loads(active_order_sess.draft_json)
        changed = False
        if draft.get("created_by_user_id") != staff.id:
            draft["created_by_user_id"] = staff.id
            draft["order_channel_override"] = "atelier"
            changed = True
        if not draft.get("recipient_name"):
            draft["recipient_name"] = f"{target_customer.first_name} {target_customer.last_name}".strip()
            changed = True
        if not draft.get("contact_phone"):
            draft["contact_phone"] = target_customer.phone
            changed = True
        if changed:
            active_order_sess.draft_json = json.dumps(draft)
            db.commit()

    reply["data"] = {
        **reply.get("data", {}),
        "staff_ordering_mode": True,
        "staff_user_id": staff.id,
        "target_customer_id": target_customer.id,
    }
    return reply


def _extract_staff_command(text_body: str) -> tuple[bool, str]:
    """Détecte si un message WhatsApp cible l'assistant personnel (/atelier ou /staff)."""
    match = STAFF_PREFIX_RE.match(text_body.strip())
    if not match:
        return False, ""
    return True, match.group(1).strip()


def _resolve_active_staff_by_phone(db: Session, wa_phone: str) -> User | None:
    """Retourne le membre du personnel actif correspondant au numéro WhatsApp."""
    normalized = normalize_phone(wa_phone if wa_phone.startswith("+") else f"+{wa_phone}")
    users = list(
        db.scalars(select(User).where(User.is_active.is_(True), User.phone.is_not(None))).all()
    )
    for user in users:
        if user.phone and normalize_phone(user.phone) == normalized:
            return user
    return None


def _handle_whatsapp_staff_command(db: Session, wa_phone: str, command_text: str) -> dict[str, Any]:
    """Traite une commande personnel sur WhatsApp sous contrôle RBAC par grade."""
    staff = _resolve_active_staff_by_phone(db, wa_phone)
    if staff is None:
        return {
            "assistant": "staff",
            "intent": "staff_unauthorized",
            "answer": "Accès refusé : ce numéro n'est pas autorisé à utiliser l'assistant personnel de l'atelier.",
            "data": {"authorized": False},
        }

    has_staff_assistant_perm = permission_registry.has_permission(staff.role_codes, ASSISTANT_STAFF_USE)
    is_courier_only = (not has_staff_assistant_perm) and ("livreur" in staff.role_codes)

    if is_courier_only:
        if not command_text:
            return {
                "assistant": "staff",
                "intent": "staff_help",
                "answer": (
                    f"Mode livreur actif ({staff.full_name}). Commandes : "
                    "'/atelier mes livraisons', '/atelier démarrer livraison #<id>', "
                    "'/atelier livrer #<id> pin <6 chiffres>'."
                ),
                "data": {"staff_user_id": staff.id, "role": "livreur"},
            }
        courier_reply = staff_commands_service.try_handle_courier_command(
            db=db,
            command_text=command_text,
            staff=staff,
        )
        if courier_reply is not None:
            return courier_reply
        return {
            "assistant": "staff",
            "intent": "staff_unauthorized",
            "answer": "Accès refusé : votre rôle livreur donne uniquement accès aux commandes de tournée et livraison.",
            "data": {"authorized": False},
        }

    if not has_staff_assistant_perm:
        return {
            "assistant": "staff",
            "intent": "staff_unauthorized",
            "answer": "Accès refusé : ce numéro n'est pas autorisé à utiliser l'assistant personnel de l'atelier.",
            "data": {"authorized": False},
        }

    if not command_text:
        return {
            "assistant": "staff",
            "intent": "staff_help",
            "answer": (
                f"Mode atelier actif ({staff.full_name}). Exemples : "
                "'/atelier alertes stock', '/atelier planning du jour', "
                "'/atelier commandes à préparer', '/atelier impayés clients', "
                "'/atelier santé système', '/atelier confirmer <id>'."
            ),
            "data": {"staff_user_id": staff.id},
        }

    action_match = STAFF_ACTION_CMD_RE.match(command_text)
    if action_match:
        verb = action_match.group(1).lower()
        action_id = int(action_match.group(2))
        try:
            if verb in ("confirmer", "valider"):
                res = actions_service.confirm_staff_action(db=db, action_id=action_id, staff=staff)
                return {
                    "assistant": "staff",
                    "intent": "action_confirmed",
                    "answer": str(res.get("message") or res.get("summary") or f"Action #{action_id} confirmée."),
                    "data": res,
                }
            res = actions_service.cancel_staff_action(db=db, action_id=action_id, staff=staff)
            return {
                "assistant": "staff",
                "intent": "action_cancelled",
                "answer": str(res.get("message") or res.get("summary") or f"Action #{action_id} annulée."),
                "data": res,
            }
        except HTTPException as exc:
            return {
                "assistant": "staff",
                "intent": "action_error",
                "answer": str(exc.detail),
                "data": {"action_id": action_id, "status_code": exc.status_code},
            }

    grade_reply = staff_commands_service.try_handle_grade_staff_command(
        db=db,
        command_text=command_text,
        staff=staff,
    )
    if grade_reply is not None:
        return grade_reply

    reply = assistant_service.answer_staff_question(db=db, question=command_text, staff=staff)
    if reply.get("intent") == "action_proposed" and reply.get("data", {}).get("action_id"):
        action_id = reply["data"]["action_id"]
        reply = {
            **reply,
            "answer": (
                f"{reply['answer']} "
                f"(Répondez 'confirmer {action_id}' ou '/atelier confirmer {action_id}' pour autoriser, 'annuler {action_id}' pour refuser)"
            ),
        }
    return reply


_customer_locks_guard = threading.Lock()
_customer_locks: dict[int, threading.Lock] = {}


def _get_customer_lock(customer_id: int) -> threading.Lock:
    """Retourne un verrou dédié par client pour sérialiser le traitement multi-messages."""
    with _customer_locks_guard:
        lock = _customer_locks.get(customer_id)
        if lock is None:
            lock = threading.Lock()
            _customer_locks[customer_id] = lock
        return lock


def _ensure_aware(dt: datetime) -> datetime:
    """Normalise un horodatage naïf en UTC."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def flush_pending_customer_messages(
    db: Session,
    *,
    customer_id: int,
    background_tasks: Any = None,
    min_quiet_seconds: float = 0.0,
) -> dict[str, Any] | None:
    """Agrège et traite en une seule réponse tous les messages texte en attente d'un client."""
    lock = _get_customer_lock(customer_id)
    with lock:
        stmt = (
            select(WhatsAppInboundMessage)
            .where(
                WhatsAppInboundMessage.customer_id == customer_id,
                WhatsAppInboundMessage.status == "pending",
            )
            .order_by(WhatsAppInboundMessage.id.asc())
        )
        bind = db.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True)
        pending = list(db.scalars(stmt).all())
        if not pending:
            return None

        now = datetime.now(timezone.utc)
        if min_quiet_seconds > 0.0:
            latest_received = _ensure_aware(pending[-1].received_at)
            elapsed = (now - latest_received).total_seconds()
            if elapsed < min_quiet_seconds:
                return None

        combined_text = "\n".join(msg.body.strip() for msg in pending if msg.body.strip())
        first_dedup_key = pending[0].external_message_id
        for msg in pending:
            msg.status = "processed"
            msg.processed_at = now
        db.commit()

        customer = db.get(Customer, customer_id)
        if customer is None or not combined_text:
            return None

        # Prise en charge humaine active (< 10 h) : un seul message doux puis silence complet si le client persiste
        active_handoff = escalation_service.get_active_handoff(db, customer.id)
        if active_handoff is not None:
            escalation_service.relay_customer_message_during_handoff(
                db,
                handoff=active_handoff,
                customer=customer,
                message=combined_text,
                background_tasks=background_tasks,
            )
            from app.models import ShopSettings

            cfg = db.get(ShopSettings, 1)
            any_engine_enabled = bool(cfg is not None and cfg.whatsapp_llm_enabled)
            if not any_engine_enabled:
                return None
            already_reminded = db.scalar(
                select(Notification.id).where(
                    Notification.customer_id == customer.id,
                    Notification.title == "Prise en charge humaine en cours",
                    Notification.created_at >= active_handoff.escalated_at,
                )
            )
            if already_reminded is None:
                soft_msg = (
                    "Votre message a bien été transmis à notre équipe. "
                    "Un membre de l'atelier va vous répondre très prochainement."
                )
                send_whatsapp_message(
                    db=db,
                    customer=customer,
                    message=soft_msg,
                    title="Prise en charge humaine en cours",
                    background_tasks=background_tasks,
                    external_message_id=first_dedup_key,
                )
                return {
                    "customer_id": customer.id,
                    "phone": customer.phone,
                    "intent": "human_handoff_waiting",
                    "answer": soft_msg,
                    "data": {"handoff_id": active_handoff.id, "handoff_active": True},
                }
            return None

        reply = llm_orchestrator.answer_whatsapp_customer_hybrid(
            db=db,
            question=combined_text,
            customer=customer,
        )
        if reply is None:
            db.add(
                Notification(
                    customer_id=customer.id,
                    channel=NotificationChannel.IN_APP,
                    title="Message WhatsApp entrant (prise en charge humaine)",
                    message=combined_text[:1000],
                    status="envoye",
                    external_message_id=first_dedup_key,
                )
            )
            db.commit()
            return None

        order_id = reply.get("data", {}).get("order_id")
        raw_suggestions = reply.get("suggestions") or []
        action_buttons = (
            [str(s).strip() for s in raw_suggestions if isinstance(s, str) and 1 <= len(s.strip()) <= 20][:3]
            if isinstance(raw_suggestions, list) and len(raw_suggestions) <= 3
            else None
        )
        send_whatsapp_message(
            db=db,
            customer=customer,
            message=reply["answer"],
            title="Réponse WhatsApp",
            order_id=int(order_id) if order_id is not None else None,
            background_tasks=background_tasks,
            external_message_id=first_dedup_key,
            buttons=action_buttons,
        )
        media_images = reply.get("data", {}).get("media_images") or []
        if isinstance(media_images, list):
            for img in media_images[:3]:
                if isinstance(img, dict) and isinstance(img.get("url"), str) and img["url"].strip():
                    send_whatsapp_image_message(
                        db=db,
                        customer=customer,
                        image_url=img["url"].strip(),
                        caption=str(img.get("caption") or "").strip() or None,
                        order_id=int(order_id) if order_id is not None else None,
                        background_tasks=background_tasks,
                    )
        return {
            "customer_id": customer.id,
            "phone": customer.phone,
            "intent": reply["intent"],
            "answer": reply["answer"],
            "data": {**reply["data"], "aggregated_messages_count": len(pending)},
        }


def _debounced_flush_worker(
    customer_id: int,
    debounce_seconds: float,
    session_factory: Any,
) -> None:
    """Attend la fenêtre de temporisation puis traite le lot agrégé de messages du client."""
    if debounce_seconds > 0.0:
        time.sleep(debounce_seconds)
    with session_factory() as db:
        flush_pending_customer_messages(
            db,
            customer_id=customer_id,
            background_tasks=None,
            min_quiet_seconds=max(0.0, debounce_seconds - 0.05),
        )


def process_incoming_webhook(
    db: Session,
    payload: dict[str, Any],
    background_tasks: Any = None,
) -> list[dict[str, Any]]:
    """Traite un événement webhook Meta Cloud API (messages entrants et statuts de livraison).

    Garantit une déduplication wamid immédiate avant tout appel LLM, agrège les
    messages consécutifs d'un même client et respecte le silence en cas d'escalade
    humaine active.
    """
    replies: list[dict[str, Any]] = []
    queued_customer_ids: list[int] = []
    debounce_seconds = max(0.0, float(settings.WHATSAPP_DEBOUNCE_SECONDS))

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
                    already_queued = db.scalar(
                        select(WhatsAppInboundMessage.id).where(
                            WhatsAppInboundMessage.external_message_id == dedup_key
                        )
                    )
                    already_notified = db.scalar(
                        select(Notification.id).where(Notification.external_message_id == dedup_key)
                    )
                    if already_queued is not None or already_notified is not None:
                        continue

                customer = get_or_create_whatsapp_customer(
                    db=db,
                    wa_phone=sender_phone,
                    contact_name=contacts.get(sender_phone),
                )

                msg_type = str(msg.get("type") or "")
                if msg_type == "location":
                    loc = msg.get("location") or {}
                    lat = loc.get("latitude")
                    lon = loc.get("longitude")
                    if lat is None or lon is None:
                        continue
                    loc_label = " ".join(
                        part for part in (str(loc.get("name") or "").strip(), str(loc.get("address") or "").strip()) if part
                    )
                    text_body = f"[GPS:{lat},{lon}] {loc_label}".strip()
                elif msg_type == "audio":
                    active_handoff = escalation_service.get_active_handoff(db, customer.id)
                    if active_handoff is not None:
                        escalation_service.relay_customer_message_during_handoff(
                            db,
                            handoff=active_handoff,
                            customer=customer,
                            message="[AUDIO reçu pendant prise en charge humaine]",
                            background_tasks=background_tasks,
                        )
                        continue
                    audio_obj = msg.get("audio") or {}
                    media_id = str(audio_obj.get("id") or "").strip()
                    dl_ok, audio_bytes, audio_mime, dl_err = media_service.download_whatsapp_media(
                        media_id,
                        expected_kind="audio",
                    )
                    tr_ok = False
                    transcribed: str | None = None
                    tr_err: str | None = dl_err
                    if dl_ok and audio_bytes:
                        tr_ok, transcribed, tr_err = media_service.transcribe_audio_groq(
                            audio_bytes,
                            mime_type=audio_mime or "audio/ogg",
                        )
                    if not tr_ok or not transcribed:
                        esc_info = escalation_service.escalate_to_human(
                            db=db,
                            customer=customer,
                            reason=f"echec_transcription_audio ({(tr_err or 'erreur')[:60]})",
                            message=f"[AUDIO non transcrit, media_id={media_id or 'inconnu'}]",
                            background_tasks=background_tasks,
                        )
                        audio_fail_msg = (
                            "Nous n'arrivons pas à transcrire votre message audio. "
                            "Un membre de l'atelier a été notifié et va prendre le relais rapidement."
                        )
                        send_whatsapp_message(
                            db=db,
                            customer=customer,
                            message=audio_fail_msg,
                            title="Audio non transcrit (escalade humaine)",
                            background_tasks=background_tasks,
                            external_message_id=dedup_key,
                        )
                        replies.append(
                            {
                                "customer_id": customer.id,
                                "phone": customer.phone,
                                "intent": "audio_transcription_failed",
                                "answer": audio_fail_msg,
                                "data": {"message_type": "audio", "error": tr_err, **esc_info},
                            }
                        )
                        continue
                    text_body = transcribed
                elif msg_type == "image":
                    img_obj = msg.get("image") or {}
                    media_id = str(img_obj.get("id") or "").strip()
                    caption = str(img_obj.get("caption") or "").strip()

                    # Respecter le silence si une prise en charge humaine est déjà active
                    active_handoff = escalation_service.get_active_handoff(db, customer.id)
                    if active_handoff is not None:
                        escalation_service.relay_customer_message_during_handoff(
                            db,
                            handoff=active_handoff,
                            customer=customer,
                            message=f"[IMAGE] {caption}" if caption else "[IMAGE reçue]",
                            background_tasks=background_tasks,
                        )
                        continue

                    dl_ok, img_bytes, img_mime, dl_err = media_service.download_whatsapp_media(
                        media_id,
                        expected_kind="image",
                    )
                    if not dl_ok or not img_bytes:
                        esc_info = escalation_service.escalate_to_human(
                            db=db,
                            customer=customer,
                            reason=f"echec_telechargement_image ({(dl_err or 'erreur')[:60]})",
                            message=f"[IMAGE non lisible] {caption}".strip(),
                            background_tasks=background_tasks,
                        )
                        img_fail_msg = (
                            "Nous avons bien reçu votre image mais nous n'avons pas pu la lire automatiquement. "
                            "Un membre de l'atelier va prendre le relais rapidement."
                        )
                        send_whatsapp_message(
                            db=db,
                            customer=customer,
                            message=img_fail_msg,
                            title="Image transmise au personnel",
                            background_tasks=background_tasks,
                            external_message_id=dedup_key,
                        )
                        replies.append(
                            {
                                "customer_id": customer.id,
                                "phone": customer.phone,
                                "intent": "image_escalated_to_human",
                                "answer": img_fail_msg,
                                "data": {"message_type": "image", "error": dl_err, **esc_info},
                            }
                        )
                        continue

                    img_reply = llm_orchestrator.answer_whatsapp_customer_image(
                        db=db,
                        customer=customer,
                        image_bytes=img_bytes,
                        mime_type=img_mime or "image/jpeg",
                        caption=caption,
                    )
                    send_whatsapp_message(
                        db=db,
                        customer=customer,
                        message=img_reply["answer"],
                        title="Réponse WhatsApp (Image)",
                        background_tasks=background_tasks,
                        external_message_id=dedup_key,
                    )
                    replies.append(
                        {
                            "customer_id": customer.id,
                            "phone": customer.phone,
                            "intent": img_reply["intent"],
                            "answer": img_reply["answer"],
                            "data": img_reply["data"],
                        }
                    )
                    continue
                elif msg_type == "text":
                    text_body = str(msg.get("text", {}).get("body", "")).strip()
                    if not text_body:
                        continue
                elif msg_type == "interactive":
                    inter = msg.get("interactive") or {}
                    btn_rep = inter.get("button_reply") or inter.get("list_reply") or {}
                    text_body = str(btn_rep.get("title") or btn_rep.get("id") or "").strip()
                    if not text_body:
                        continue
                elif msg_type == "button":
                    btn_obj = msg.get("button") or {}
                    text_body = str(btn_obj.get("text") or btn_obj.get("payload") or "").strip()
                    if not text_body:
                        continue
                elif msg_type in ("reaction", "sticker"):
                    continue
                else:
                    active_handoff = escalation_service.get_active_handoff(db, customer.id)
                    if active_handoff is not None:
                        escalation_service.relay_customer_message_during_handoff(
                            db,
                            handoff=active_handoff,
                            customer=customer,
                            message=f"[{msg_type.upper() or 'MEDIA'} reçu pendant prise en charge humaine]",
                            background_tasks=background_tasks,
                        )
                        continue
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
                            "data": {"message_type": msg_type},
                        }
                    )
                    continue

                is_staff_cmd, staff_cmd_text = _extract_staff_command(text_body)
                if is_staff_cmd:
                    reply = _handle_whatsapp_staff_command(
                        db=db,
                        wa_phone=sender_phone,
                        command_text=staff_cmd_text,
                    )
                    send_whatsapp_message(
                        db=db,
                        customer=customer,
                        message=reply["answer"],
                        title="Assistant Personnel WhatsApp",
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
                    continue

                # Mode /commande pour tout le personnel actif (et continuation sans préfixe jusqu'à /fin)
                active_staff_ordering = _get_active_staff_ordering_session(db, customer.id)
                if STAFF_ORDER_START_RE.match(text_body) or active_staff_ordering is not None:
                    staff_user = _resolve_active_staff_by_phone(db, sender_phone)
                    if staff_user is None:
                        denied_reply = {
                            "assistant": "staff",
                            "intent": "staff_unauthorized",
                            "answer": "Accès refusé : le mode /commande est réservé au personnel actif de l'atelier.",
                            "data": {"authorized": False},
                        }
                    else:
                        denied_reply = _handle_staff_ordering_mode(
                            db=db,
                            staff=staff_user,
                            staff_customer=customer,
                            text_body=text_body,
                        )
                    send_whatsapp_message(
                        db=db,
                        customer=customer,
                        message=denied_reply["answer"],
                        title="Mode Commande Personnel WhatsApp",
                        background_tasks=background_tasks,
                        external_message_id=dedup_key,
                    )
                    replies.append(
                        {
                            "customer_id": customer.id,
                            "phone": customer.phone,
                            "intent": denied_reply["intent"],
                            "answer": denied_reply["answer"],
                            "data": denied_reply["data"],
                        }
                    )
                    continue

                # Routage libre du personnel actif sans préfixe /atelier
                active_staff_user = _resolve_active_staff_by_phone(db, sender_phone)
                if active_staff_user is not None:
                    if STAFF_ACTION_CMD_RE.match(text_body.strip()):
                        staff_reply = _handle_whatsapp_staff_command(
                            db=db,
                            wa_phone=sender_phone,
                            command_text=text_body.strip(),
                        )
                    else:
                        staff_reply = llm_orchestrator.answer_whatsapp_staff_hybrid(
                            db=db,
                            question=text_body,
                            staff=active_staff_user,
                            staff_customer=customer,
                            fallback_handler=lambda cmd, _phone=sender_phone: _handle_whatsapp_staff_command(
                                db=db,
                                wa_phone=_phone,
                                command_text=cmd,
                            ),
                        )
                    send_whatsapp_message(
                        db=db,
                        customer=customer,
                        message=staff_reply["answer"],
                        title="Assistant Personnel WhatsApp",
                        background_tasks=background_tasks,
                        external_message_id=dedup_key,
                    )
                    replies.append(
                        {
                            "customer_id": customer.id,
                            "phone": customer.phone,
                            "intent": staff_reply["intent"],
                            "answer": staff_reply["answer"],
                            "data": staff_reply["data"],
                        }
                    )
                    continue

                # Enregistrement immédiat dans la file pour déduplication wamid et agrégation multi-messages
                try:
                    db.add(
                        WhatsAppInboundMessage(
                            customer_id=customer.id,
                            external_message_id=dedup_key,
                            message_type="text",
                            body=text_body,
                            status="pending",
                            received_at=datetime.now(timezone.utc),
                        )
                    )
                    db.commit()
                except IntegrityError:
                    db.rollback()
                    continue
                if customer.id not in queued_customer_ids:
                    queued_customer_ids.append(customer.id)

    for customer_id in queued_customer_ids:
        if debounce_seconds > 0.0 and background_tasks is not None:
            bind = db.get_bind()
            session_factory = sessionmaker(autocommit=False, autoflush=False, bind=bind)
            background_tasks.add_task(
                _debounced_flush_worker,
                customer_id,
                debounce_seconds,
                session_factory,
            )
        else:
            flushed = flush_pending_customer_messages(
                db,
                customer_id=customer_id,
                background_tasks=background_tasks,
                min_quiet_seconds=0.0,
            )
            if flushed is not None:
                replies.append(flushed)

    return replies
