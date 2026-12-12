"""Service dispatcher unifié de notifications multi-canaux (In-App, Email, SMS, WhatsApp).

Fournit des adaptateurs légers sans dépendance externe (smtplib pour Email SMTP,
urllib pour Email API HTTP, passerelle SMS HTTP et WhatsApp Cloud API), gère
l'envoi asynchrone via BackgroundTasks, la mise à jour fiable des statuts et
erreurs en base, la relance des échecs et les notifications automatiques sur
les événements métier clés.
"""

from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
import smtplib
import threading
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.http_client import post_json
from app.core.modules import module_registry
from app.models import Customer, Notification, NotificationChannel, Order, OrderChannel, OrderStatus

_NOTIFICATION_EXECUTOR_LOCK = threading.Lock()
_NOTIFICATION_EXECUTOR: ThreadPoolExecutor | None = None
MAX_NOTIFICATION_RETRIES = 5


def _get_notification_executor() -> ThreadPoolExecutor:
    """Retourne le pool de threads actif (initialisé paresseusement et recréé après arrêt)."""
    global _NOTIFICATION_EXECUTOR
    with _NOTIFICATION_EXECUTOR_LOCK:
        if _NOTIFICATION_EXECUTOR is None:
            _NOTIFICATION_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="notif-dispatch")
        return _NOTIFICATION_EXECUTOR


def shutdown_notification_executor(*, wait: bool = True) -> None:
    """Arrête proprement le pool de threads de notifications et réinitialise le singleton."""
    global _NOTIFICATION_EXECUTOR
    with _NOTIFICATION_EXECUTOR_LOCK:
        executor = _NOTIFICATION_EXECUTOR
        _NOTIFICATION_EXECUTOR = None
    if executor is not None:
        executor.shutdown(wait=wait, cancel_futures=False)


def _run_or_submit_dispatch(job: tuple[Any, ...]) -> None:
    """Exécute un envoi post-commit dans le pool asynchrone (ou synchronement après commit en test)."""
    if settings.ENVIRONMENT.lower() == "test":
        dispatch_notification_and_update_status(*job)
    else:
        _get_notification_executor().submit(dispatch_notification_and_update_status, *job)


def _enqueue_post_commit_dispatch(db: Session, job: tuple[Any, ...]) -> None:
    """Enregistre un envoi externe à déclencher strictement après db.commit() (annulé sur rollback)."""
    queue: list[tuple[Any, ...]] = db.info.setdefault("_pending_notification_dispatches", [])
    queue.append(job)
    if db.info.get("_notif_hooks_attached"):
        return

    def _on_after_commit(session: Session) -> None:
        pending = session.info.pop("_pending_notification_dispatches", [])
        for item in pending:
            _run_or_submit_dispatch(item)

    def _on_after_rollback(session: Session) -> None:
        session.info.pop("_pending_notification_dispatches", None)

    event.listen(db, "after_commit", _on_after_commit)
    event.listen(db, "after_rollback", _on_after_rollback)
    db.info["_notif_hooks_attached"] = True


def _is_email_configured() -> bool:
    """Indique si le fournisseur d'e-mail (SMTP ou HTTP API) dispose de ses paramètres requis."""
    return (
        bool(settings.SMTP_HOST)
        if settings.EMAIL_PROVIDER.lower() == "smtp"
        else bool(settings.EMAIL_API_URL and settings.EMAIL_API_KEY)
    )


def _is_sms_configured() -> bool:
    """Indique si la passerelle SMS HTTP dispose de son URL et de sa clé API."""
    return bool(settings.SMS_API_URL and settings.SMS_API_KEY)


def _is_whatsapp_configured() -> bool:
    """Indique si WhatsApp Cloud API est configuré et si le module assistants_whatsapp est actif."""
    return bool(
        module_registry.is_enabled("assistants_whatsapp")
        and settings.WHATSAPP_ACCESS_TOKEN
        and settings.WHATSAPP_PHONE_NUMBER_ID
    )


def get_channels_status() -> dict[str, dict[str, Any]]:
    """Retourne l'état opérationnel de chaque canal sans exposer de secrets."""
    email_configured = _is_email_configured()
    sms_configured = _is_sms_configured()
    whatsapp_configured = _is_whatsapp_configured()

    inactive_mode = "desactive" if settings.is_production else "simule"

    return {
        "in_app": {"enabled": True, "configured": True, "mode": "live"},
        "email": {
            "enabled": settings.EMAIL_ENABLED,
            "configured": email_configured,
            "provider": settings.EMAIL_PROVIDER.lower(),
            "mode": "live" if (settings.EMAIL_ENABLED and email_configured) else inactive_mode,
        },
        "sms": {
            "enabled": settings.SMS_ENABLED,
            "configured": sms_configured,
            "mode": "live" if (settings.SMS_ENABLED and sms_configured) else inactive_mode,
        },
        "whatsapp": {
            "enabled": settings.WHATSAPP_ENABLED,
            "configured": whatsapp_configured,
            "template_configured": bool(settings.WHATSAPP_TEMPLATE_ORDER_UPDATE.strip()),
            "mode": "live" if (settings.WHATSAPP_ENABLED and whatsapp_configured) else inactive_mode,
        },
    }


def dispatch_email_smtp(to_email: str, subject: str, body: str) -> tuple[bool, str | None, str | None]:
    """Envoie un e-mail via SMTP (TLS ou SSL) en utilisant la bibliothèque standard."""
    if not settings.SMTP_HOST:
        return False, None, "SMTP_HOST non configuré"
    msg = EmailMessage()
    msg["From"] = settings.EMAIL_FROM
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body)

    try:
        if settings.SMTP_PORT == 465:
            with smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, timeout=10) as smtp:
                if settings.SMTP_USERNAME and settings.SMTP_PASSWORD:
                    smtp.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=10) as smtp:
                if settings.SMTP_USE_TLS:
                    smtp.starttls()
                if settings.SMTP_USERNAME and settings.SMTP_PASSWORD:
                    smtp.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
                smtp.send_message(msg)
        return True, None, None
    except Exception as exc:
        return False, None, f"Erreur SMTP : {str(exc)[:280]}"


def dispatch_email_http(to_email: str, subject: str, body: str) -> tuple[bool, str | None, str | None]:
    """Envoie un e-mail via une API HTTP JSON générique (Resend, Brevo, Mailgun)."""
    if not (settings.EMAIL_API_URL and settings.EMAIL_API_KEY):
        return False, None, "EMAIL_API_URL ou EMAIL_API_KEY non configuré"
    ok, _status_code, parsed, err = post_json(
        settings.EMAIL_API_URL,
        payload={
            "from": settings.EMAIL_FROM,
            "to": [to_email],
            "subject": subject,
            "text": body,
        },
        headers={"Authorization": f"Bearer {settings.EMAIL_API_KEY}"},
        timeout_seconds=10.0,
        max_retries=2,
    )
    if ok:
        ext_id: str | None = None
        if parsed:
            val = parsed.get("id") or parsed.get("messageId")
            ext_id = str(val)[:128] if val else None
        return True, ext_id, None
    return False, None, err or "Erreur HTTP Email"


def dispatch_sms_http(to_phone: str, message: str) -> tuple[bool, str | None, str | None]:
    """Envoie un SMS via une passerelle HTTP JSON configurable."""
    if not (settings.SMS_API_URL and settings.SMS_API_KEY):
        return False, None, "SMS_API_URL ou SMS_API_KEY non configuré"
    ok, _status_code, parsed, err = post_json(
        settings.SMS_API_URL,
        payload={
            "sender": settings.SMS_SENDER_ID,
            "to": to_phone,
            "message": message,
        },
        headers={"Authorization": f"Bearer {settings.SMS_API_KEY}"},
        timeout_seconds=10.0,
        max_retries=2,
    )
    if ok:
        ext_id: str | None = None
        if parsed:
            val = parsed.get("id") or parsed.get("sid") or parsed.get("message_id")
            ext_id = str(val)[:128] if val else None
        return True, ext_id, None
    return False, None, err or "Erreur HTTP SMS"


def _dispatch_to_provider(
    channel: NotificationChannel,
    recipient: str,
    title: str,
    message: str,
    *,
    prefer_whatsapp_template: bool = False,
) -> tuple[bool, str | None, str | None]:
    """Aiguille l'envoi réel vers l'adaptateur correspondant au canal."""
    if channel == NotificationChannel.EMAIL:
        if settings.EMAIL_PROVIDER.lower() == "http_api":
            return dispatch_email_http(recipient, title, message)
        return dispatch_email_smtp(recipient, title, message)
    if channel == NotificationChannel.SMS:
        return dispatch_sms_http(recipient, message)
    if channel == NotificationChannel.WHATSAPP:
        if not module_registry.is_enabled("assistants_whatsapp"):
            return False, None, "Module assistants_whatsapp désactivé"
        from app.modules.assistants_whatsapp import whatsapp_service

        template_name = settings.WHATSAPP_TEMPLATE_ORDER_UPDATE.strip()
        if prefer_whatsapp_template and template_name:
            return whatsapp_service.dispatch_whatsapp_template_http(
                phone=recipient,
                template_name=template_name,
                body_params=[title, message],
            )
        return whatsapp_service.dispatch_whatsapp_http(
            recipient,
            message,
            fallback_template=template_name or None,
            template_params=[title, message],
        )
    return True, None, None


def _is_channel_live(channel: NotificationChannel) -> bool:
    """Indique si un canal externe est activé et configuré pour l'envoi réel (aligné avec get_channels_status)."""
    if channel == NotificationChannel.IN_APP:
        return True
    if channel == NotificationChannel.EMAIL:
        return bool(settings.EMAIL_ENABLED and _is_email_configured())
    if channel == NotificationChannel.SMS:
        return bool(settings.SMS_ENABLED and _is_sms_configured())
    if channel == NotificationChannel.WHATSAPP:
        return bool(settings.WHATSAPP_ENABLED and _is_whatsapp_configured())
    return False


def _resolve_recipient(
    channel: NotificationChannel,
    customer: Customer | None,
    recipient_email: str | None,
    recipient_phone: str | None,
) -> str | None:
    """Résout l'adresse e-mail ou le numéro de téléphone cible selon le canal."""
    if channel == NotificationChannel.EMAIL:
        return recipient_email or (customer.email if customer else None)
    if channel in (NotificationChannel.SMS, NotificationChannel.WHATSAPP):
        return recipient_phone or (customer.phone if customer else None)
    return None


def _assign_external_message_id_if_unique(db: Session, notif: Notification, ext_id: str | None) -> None:
    """Affecte external_message_id (tronqué à 128 car.) uniquement s'il n'existe pas déjà en base."""
    if not ext_id or notif.external_message_id:
        return
    clean_ext_id = ext_id[:128]
    existing = db.scalar(select(Notification).where(Notification.external_message_id == clean_ext_id))
    if existing is None:
        notif.external_message_id = clean_ext_id


def dispatch_notification_and_update_status(
    notification_id: int,
    channel: NotificationChannel,
    recipient: str,
    title: str,
    message: str,
    session_factory: Any = SessionLocal,
    prefer_whatsapp_template: bool = False,
) -> bool:
    """Exécute l'envoi externe en tâche de fond et met à jour le statut en base (jamais bloqué en_cours)."""
    try:
        ok, ext_id, err_detail = _dispatch_to_provider(
            channel,
            recipient,
            title,
            message,
            prefer_whatsapp_template=prefer_whatsapp_template,
        )
    except Exception as exc:
        ok, ext_id, err_detail = False, None, f"{type(exc).__name__}: {exc}"[:500]
    with session_factory() as db:
        notif = db.get(Notification, notification_id)
        if notif is not None:
            notif.status = "envoye" if ok else "echec"
            notif.error_detail = err_detail
            _assign_external_message_id_if_unique(db, notif, ext_id)
            db.commit()
    return ok


def send_notification(
    db: Session,
    *,
    channel: NotificationChannel,
    title: str,
    message: str,
    sensitive_body: str | None = None,
    customer: Customer | None = None,
    customer_id: int | None = None,
    order_id: int | None = None,
    recipient_email: str | None = None,
    recipient_phone: str | None = None,
    background_tasks: Any = None,
    commit: bool = True,
) -> Notification:
    """Enregistre et distribue une notification sur le canal demandé sans jamais persister de secret.

    Si `sensitive_body` est fourni, ce contenu est transmis au fournisseur externe mais seul `message`
    (version masquée) est persisté en base dans `notifications.message`.
    """
    if customer is None and customer_id is not None:
        customer = db.get(Customer, customer_id)
    resolved_customer_id = customer.id if customer is not None else customer_id

    outbound_message = sensitive_body if sensitive_body is not None else message
    delivery_status = "envoye"
    ext_id: str | None = None
    err_detail: str | None = None
    should_dispatch_bg = False
    should_dispatch_post_commit = False
    should_dispatch_after_own_commit = False
    target_recipient: str | None = None
    prefer_wa_template = False

    if channel != NotificationChannel.IN_APP:
        target_recipient = _resolve_recipient(channel, customer, recipient_email, recipient_phone)
        if (
            channel == NotificationChannel.WHATSAPP
            and settings.WHATSAPP_TEMPLATE_ORDER_UPDATE.strip()
            and module_registry.is_enabled("assistants_whatsapp")
        ):
            from app.modules.assistants_whatsapp import whatsapp_service

            prefer_wa_template = not whatsapp_service.has_recent_whatsapp_session(db, resolved_customer_id)
        if not _is_channel_live(channel):
            if settings.is_production:
                delivery_status = "echec"
                err_detail = f"Canal {channel.value} désactivé ou non configuré en production"
            else:
                delivery_status = "simule"
        elif not target_recipient:
            delivery_status = "echec"
            err_detail = f"Destinataire manquant pour le canal {channel.value}"
        elif background_tasks is not None:
            delivery_status = "en_cours"
            should_dispatch_bg = True
        elif not commit:
            delivery_status = "en_cours"
            should_dispatch_post_commit = True
        else:
            delivery_status = "en_cours"
            should_dispatch_after_own_commit = True

    notif = Notification(
        customer_id=resolved_customer_id,
        order_id=order_id,
        channel=channel,
        title=title[:160],
        message=message,
        status=delivery_status,
        external_message_id=ext_id,
        error_detail=err_detail,
    )
    db.add(notif)
    if commit:
        db.commit()
        db.refresh(notif)
    else:
        db.flush()

    if target_recipient is not None and (
        should_dispatch_bg or should_dispatch_post_commit or should_dispatch_after_own_commit
    ):
        bind = db.get_bind()
        session_factory = sessionmaker(autocommit=False, autoflush=False, bind=bind)
        job = (
            notif.id,
            channel,
            target_recipient,
            notif.title,
            outbound_message,
            session_factory,
            prefer_wa_template,
        )
        if should_dispatch_bg and background_tasks is not None:
            background_tasks.add_task(dispatch_notification_and_update_status, *job)
        elif should_dispatch_post_commit:
            _enqueue_post_commit_dispatch(db, job)
        elif should_dispatch_after_own_commit:
            _run_or_submit_dispatch(job)
            if settings.ENVIRONMENT.lower() == "test":
                db.refresh(notif)

    return notif


_MASKED_SECRET_MARKERS: tuple[str, ...] = (
    "masqué pour sécurité",
    "masqué dans l'historique",
)


def retry_failed_notification(
    db: Session,
    notification_id: int,
    background_tasks: Any = None,
    *,
    is_admin: bool = True,
) -> Notification:
    """Relance l'envoi d'une notification précédemment marquée en échec (sauf secrets masqués)."""
    notif = db.scalar(
        select(Notification).where(Notification.id == notification_id).with_for_update()
    )
    if notif is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification introuvable")
    if notif.customer_id is None and not is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Seul un administrateur peut relancer une notification interne staff.",
        )
    if notif.status != "echec":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Seule une notification en échec peut être relancée",
        )
    if any(marker in (notif.message or "") for marker in _MASKED_SECRET_MARKERS):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible de relancer une notification contenant un code temporaire masqué ; générez une nouvelle demande.",
        )
    if int(notif.retry_count or 0) >= MAX_NOTIFICATION_RETRIES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Nombre maximal de relances atteint ({MAX_NOTIFICATION_RETRIES}).",
        )
    if notif.channel == NotificationChannel.IN_APP:
        notif.retry_count = int(notif.retry_count or 0) + 1
        notif.status = "envoye"
        notif.error_detail = None
        db.commit()
        db.refresh(notif)
        return notif

    customer = db.get(Customer, notif.customer_id) if notif.customer_id is not None else None
    recipient = _resolve_recipient(notif.channel, customer, None, None)
    if not recipient:
        notif.retry_count = int(notif.retry_count or 0) + 1
        notif.error_detail = f"Destinataire introuvable pour le canal {notif.channel.value}"
        db.commit()
        db.refresh(notif)
        return notif

    if not _is_channel_live(notif.channel):
        notif.retry_count = int(notif.retry_count or 0) + 1
        if settings.is_production:
            notif.status = "echec"
            notif.error_detail = f"Canal {notif.channel.value} désactivé ou non configuré en production"
        else:
            notif.status = "simule"
            notif.error_detail = None
        db.commit()
        db.refresh(notif)
        return notif

    prefer_wa_template = False
    if (
        notif.channel == NotificationChannel.WHATSAPP
        and settings.WHATSAPP_TEMPLATE_ORDER_UPDATE.strip()
        and module_registry.is_enabled("assistants_whatsapp")
    ):
        from app.modules.assistants_whatsapp import whatsapp_service

        prefer_wa_template = not whatsapp_service.has_recent_whatsapp_session(db, notif.customer_id)

    notif.retry_count = int(notif.retry_count or 0) + 1
    if background_tasks is not None:
        notif.status = "en_cours"
        notif.error_detail = None
        db.commit()
        db.refresh(notif)
        bind = db.get_bind()
        session_factory = sessionmaker(autocommit=False, autoflush=False, bind=bind)
        background_tasks.add_task(
            dispatch_notification_and_update_status,
            notif.id,
            notif.channel,
            recipient,
            notif.title,
            notif.message,
            session_factory,
            prefer_wa_template,
        )
        return notif

    try:
        ok, ext_id, err_detail = _dispatch_to_provider(
            notif.channel,
            recipient,
            notif.title,
            notif.message,
            prefer_whatsapp_template=prefer_wa_template,
        )
    except Exception as exc:
        ok, ext_id, err_detail = False, None, f"{type(exc).__name__}: {exc}"[:500]
    notif.status = "envoye" if ok else "echec"
    notif.error_detail = err_detail
    _assign_external_message_id_if_unique(db, notif, ext_id)
    db.commit()
    db.refresh(notif)
    return notif


def _select_best_external_channel(
    customer: Customer,
    *,
    skip_whatsapp: bool = False,
) -> NotificationChannel | None:
    """Sélectionne un seul canal externe actif en respectant la préférence client et l'opt-in WhatsApp."""
    pref = (customer.preferred_channel or "").strip().lower()
    if pref == NotificationChannel.IN_APP.value:
        return None

    available: list[NotificationChannel] = []
    if (
        not skip_whatsapp
        and module_registry.is_enabled("assistants_whatsapp")
        and bool(getattr(customer, "whatsapp_opt_in", True))
        and _is_channel_live(NotificationChannel.WHATSAPP)
        and customer.phone
    ):
        available.append(NotificationChannel.WHATSAPP)
    if _is_channel_live(NotificationChannel.SMS) and customer.phone:
        available.append(NotificationChannel.SMS)
    if _is_channel_live(NotificationChannel.EMAIL) and customer.email:
        available.append(NotificationChannel.EMAIL)

    if not available:
        return None
    for ch in available:
        if ch.value == pref:
            return ch
    return available[0]


def _notify_customer_multichannel(
    db: Session,
    *,
    customer: Customer | None,
    order_id: int | None,
    title: str,
    message: str,
    sensitive_body: str | None = None,
    commit: bool = False,
    skip_whatsapp: bool = False,
) -> None:
    """Envoie la notification in-app et relaye sur le meilleur canal externe actif (préférence + opt-in)."""
    if customer is None:
        return
    send_notification(
        db,
        channel=NotificationChannel.IN_APP,
        title=title,
        message=message,
        customer=customer,
        order_id=order_id,
        commit=commit,
    )
    best_external = _select_best_external_channel(customer, skip_whatsapp=skip_whatsapp)
    if best_external is not None:
        send_notification(
            db,
            channel=best_external,
            title=title,
            message=message,
            sensitive_body=sensitive_body,
            customer=customer,
            order_id=order_id,
            commit=commit,
        )


def notify_order_created(db: Session, order: Order) -> None:
    """Notifie le client de l'enregistrement de sa commande en transmettant le PIN sans le persister en clair."""
    customer = db.get(Customer, order.customer_id)
    has_pin = order.delivery is not None and bool(order.delivery.delivery_pin)
    safe_message = (
        f"Votre commande {order.reference} d'un montant de {order.total_amount} a bien été enregistrée."
        + (
            " Un code PIN de réception à remettre au livreur vous a été transmis (masqué dans l'historique)."
            if has_pin
            else ""
        )
    )
    sensitive_message = (
        f"Votre commande {order.reference} d'un montant de {order.total_amount} a bien été enregistrée."
        f" Votre code PIN de réception à remettre au livreur est : {order.delivery.delivery_pin}."
        if has_pin and order.delivery is not None
        else None
    )
    _notify_customer_multichannel(
        db,
        customer=customer,
        order_id=order.id,
        title=f"Confirmation de commande {order.reference}",
        message=safe_message,
        sensitive_body=sensitive_message,
        commit=False,
        skip_whatsapp=(order.channel == OrderChannel.WHATSAPP),
    )


def notify_order_status_changed(db: Session, order: Order, new_status: OrderStatus) -> None:
    """Notifie le client lors des jalons importants du cycle de vie de sa commande."""
    labels: dict[OrderStatus, str] = {
        OrderStatus.CONFIRMED: "Votre commande a été confirmée par l'atelier.",
        OrderStatus.IN_PREPARATION: "Votre commande est actuellement en cours de préparation à l'atelier.",
        OrderStatus.READY: "Votre commande est prête.",
        OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP: "Votre commande est en cours de livraison ou disponible au retrait.",
        OrderStatus.DELIVERED_OR_PICKED_UP: "Votre commande a été remise. Merci de votre confiance.",
        OrderStatus.CANCELLED: "Votre commande a été annulée.",
        OrderStatus.REFUSED: "Votre commande n'a pas pu être acceptée par l'atelier.",
    }
    text = labels.get(new_status)
    if not text:
        return
    customer = db.get(Customer, order.customer_id)
    _notify_customer_multichannel(
        db,
        customer=customer,
        order_id=order.id,
        title=f"Suivi commande {order.reference}",
        message=f"Commande {order.reference} : {text}",
        commit=False,
    )


def notify_password_reset(
    db: Session,
    *,
    reset_token: str,
    customer: Customer | None = None,
    recipient_email: str | None = None,
) -> None:
    """Envoie le jeton de réinitialisation de mot de passe sans jamais le persister en clair en base."""
    title = "Réinitialisation de votre mot de passe"
    safe_message = (
        f"Demande de réinitialisation de mot de passe "
        f"(jeton temporaire valable {settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES} min, masqué pour sécurité)."
    )
    secret_message = (
        f"Utilisez ce jeton temporaire (valable {settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES} min) "
        f"pour réinitialiser votre mot de passe : {reset_token}"
    )
    if recipient_email:
        send_notification(
            db,
            channel=NotificationChannel.EMAIL,
            title=title,
            message=safe_message,
            sensitive_body=secret_message,
            customer=customer,
            recipient_email=recipient_email,
            commit=True,
        )
        return

    if customer is None:
        return

    # Sélection du premier canal actif (EMAIL -> SMS -> WHATSAPP), avec repli simulé hors prod
    selected_channel: NotificationChannel | None = None
    if customer.email and _is_channel_live(NotificationChannel.EMAIL):
        selected_channel = NotificationChannel.EMAIL
    elif customer.phone and _is_channel_live(NotificationChannel.SMS):
        selected_channel = NotificationChannel.SMS
    elif customer.phone and _is_channel_live(NotificationChannel.WHATSAPP):
        selected_channel = NotificationChannel.WHATSAPP
    elif customer.email:
        selected_channel = NotificationChannel.EMAIL
    elif customer.phone:
        selected_channel = NotificationChannel.SMS if settings.SMS_ENABLED else NotificationChannel.WHATSAPP

    if selected_channel is not None:
        send_notification(
            db,
            channel=selected_channel,
            title=title,
            message=safe_message,
            sensitive_body=secret_message,
            customer=customer,
            commit=True,
        )


def notify_phone_claim_otp(
    db: Session,
    *,
    customer: Customer,
    otp_code: str,
    expire_minutes: int = 10,
) -> None:
    """Envoie un code OTP de vérification de téléphone sans jamais persister le code en clair en base."""
    title = "Vérification de votre numéro de téléphone"
    safe_message = (
        f"Code OTP de vérification de téléphone envoyé (valable {expire_minutes} min, masqué pour sécurité)."
    )
    secret_message = (
        f"Votre code de vérification pour rattacher votre compte client est : {otp_code} "
        f"(valable {expire_minutes} min)."
    )
    channel = NotificationChannel.SMS if settings.SMS_ENABLED else NotificationChannel.WHATSAPP
    send_notification(
        db,
        channel=channel,
        title=title,
        message=safe_message,
        sensitive_body=secret_message,
        customer=customer,
        commit=True,
    )

