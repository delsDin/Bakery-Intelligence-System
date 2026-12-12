"""Service centralisé d'escalade humaine, destinataires autorisés et reprise automatique.

Gère :
1. La liste des membres du personnel explicitement autorisés en base
   (table assistant_escalation_recipients) à recevoir les alertes WhatsApp et web.
2. L'état de prise en charge humaine (table assistant_human_handoffs) pendant lequel
   l'assistant se tait automatiquement jusqu'à réactivation manuelle ou expiration
   du délai configuré (10 h par défaut).
3. Le relais des messages entrants du client vers le personnel désigné.
"""

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.models import (
    AssistantEscalationRecipient,
    AssistantHumanHandoff,
    Customer,
    Notification,
    NotificationChannel,
    User,
)


def _ensure_aware(dt: datetime) -> datetime:
    """Normalise un horodatage naïf en UTC."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def list_escalation_recipients(db: Session) -> list[dict[str, Any]]:
    """Retourne tous les destinataires d'escalade enregistrés avec leur identité."""
    rows = list(
        db.scalars(
            select(AssistantEscalationRecipient).order_by(AssistantEscalationRecipient.id.asc())
        ).all()
    )
    output: list[dict[str, Any]] = []
    for rec in rows:
        user = db.get(User, rec.user_id)
        if user is None:
            continue
        output.append(
            {
                "id": rec.id,
                "user_id": user.id,
                "full_name": user.full_name,
                "email": user.email,
                "phone": user.phone,
                "roles": sorted(user.role_codes),
                "notify_whatsapp": rec.notify_whatsapp,
                "notify_in_app": rec.notify_in_app,
                "is_active": rec.is_active,
            }
        )
    return output


def upsert_escalation_recipient(
    db: Session,
    *,
    user_id: int,
    notify_whatsapp: bool = True,
    notify_in_app: bool = True,
    is_active: bool = True,
) -> dict[str, Any]:
    """Ajoute ou met à jour un membre du personnel comme destinataire d'escalade."""
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Utilisateur personnel actif introuvable.",
        )

    rec = db.scalar(
        select(AssistantEscalationRecipient).where(AssistantEscalationRecipient.user_id == user_id)
    )
    if rec is None:
        rec = AssistantEscalationRecipient(
            user_id=user_id,
            notify_whatsapp=notify_whatsapp,
            notify_in_app=notify_in_app,
            is_active=is_active,
        )
        db.add(rec)
    else:
        rec.notify_whatsapp = notify_whatsapp
        rec.notify_in_app = notify_in_app
        rec.is_active = is_active
    db.commit()
    db.refresh(rec)

    return {
        "id": rec.id,
        "user_id": user.id,
        "full_name": user.full_name,
        "email": user.email,
        "phone": user.phone,
        "roles": sorted(user.role_codes),
        "notify_whatsapp": rec.notify_whatsapp,
        "notify_in_app": rec.notify_in_app,
        "is_active": rec.is_active,
    }


def remove_escalation_recipient(db: Session, *, user_id: int) -> bool:
    """Supprime un destinataire d'escalade par identifiant utilisateur."""
    rec = db.scalar(
        select(AssistantEscalationRecipient).where(AssistantEscalationRecipient.user_id == user_id)
    )
    if rec is None:
        return False
    db.delete(rec)
    db.commit()
    return True


def get_active_handoff(db: Session, customer_id: int) -> AssistantHumanHandoff | None:
    """Retourne la prise en charge humaine active d'un client, ou la résout si les 10 h sont écoulées."""
    now = datetime.now(timezone.utc)
    handoff = db.scalar(
        select(AssistantHumanHandoff)
        .where(
            AssistantHumanHandoff.customer_id == customer_id,
            AssistantHumanHandoff.status == "active",
        )
        .order_by(AssistantHumanHandoff.id.desc())
    )
    if handoff is None:
        return None
    if _ensure_aware(handoff.auto_resume_at) <= now:
        handoff.status = "resolved"
        handoff.resolved_at = now
        db.commit()
        return None
    return handoff


def list_active_handoffs(db: Session) -> list[dict[str, Any]]:
    """Liste toutes les prises en charge humaines actives (en résolvant celles expirées)."""
    now = datetime.now(timezone.utc)
    rows = list(
        db.scalars(
            select(AssistantHumanHandoff)
            .where(AssistantHumanHandoff.status == "active")
            .order_by(AssistantHumanHandoff.escalated_at.desc())
        ).all()
    )
    active_list: list[dict[str, Any]] = []
    dirty = False
    for row in rows:
        if _ensure_aware(row.auto_resume_at) <= now:
            row.status = "resolved"
            row.resolved_at = now
            dirty = True
            continue
        cust = db.get(Customer, row.customer_id)
        active_list.append(
            {
                "id": row.id,
                "customer_id": row.customer_id,
                "customer_name": f"{cust.first_name} {cust.last_name}".strip() if cust else "Inconnu",
                "customer_phone": cust.phone if cust else "",
                "reason": row.reason,
                "last_customer_message": row.last_customer_message,
                "status": row.status,
                "escalated_at": row.escalated_at.isoformat(),
                "auto_resume_at": row.auto_resume_at.isoformat(),
            }
        )
    if dirty:
        db.commit()
    return active_list


def resume_bot_for_customer(
    db: Session,
    *,
    customer_id: int,
    resolved_by_user_id: int | None = None,
) -> int:
    """Réactive manuellement l'assistant pour un client et clôture la prise en charge humaine."""
    now = datetime.now(timezone.utc)
    rows = list(
        db.scalars(
            select(AssistantHumanHandoff).where(
                AssistantHumanHandoff.customer_id == customer_id,
                AssistantHumanHandoff.status == "active",
            )
        ).all()
    )
    for row in rows:
        row.status = "resolved"
        row.resolved_at = now
        row.resolved_by_user_id = resolved_by_user_id
    if rows:
        db.commit()
    return len(rows)


def _notify_escalation_recipients(
    db: Session,
    *,
    customer: Customer,
    title: str,
    alert_text: str,
    background_tasks: Any = None,
) -> list[dict[str, Any]]:
    """Envoie les notifications web et WhatsApp aux seuls membres explicitement inscrits en base."""
    from app.modules.assistants_whatsapp import whatsapp_service

    recipients = list(
        db.scalars(
            select(AssistantEscalationRecipient).where(AssistantEscalationRecipient.is_active.is_(True))
        ).all()
    )
    notified: list[dict[str, Any]] = []
    is_live_wa = bool(
        settings.WHATSAPP_ENABLED and settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID
    )

    for rec in recipients:
        user = db.get(User, rec.user_id)
        if user is None or not user.is_active:
            continue

        channels_sent: list[str] = []
        if rec.notify_in_app:
            db.add(
                Notification(
                    customer_id=customer.id,
                    channel=NotificationChannel.IN_APP,
                    title=f"{title} [Personnel: {user.full_name}]",
                    message=alert_text[:1000],
                    status="envoye",
                )
            )
            channels_sent.append("in_app")

        if rec.notify_whatsapp and user.phone:
            err_detail: str | None = None
            outbound_wamid: str | None = None
            if is_live_wa:
                if background_tasks is not None:
                    wa_status = "en_cours"
                else:
                    ok, outbound_wamid, err_detail = whatsapp_service.dispatch_whatsapp_http(
                        phone=user.phone,
                        message=alert_text,
                    )
                    wa_status = "envoye" if ok else "echec"
            else:
                wa_status = "simule"

            wa_notif = Notification(
                customer_id=customer.id,
                channel=NotificationChannel.WHATSAPP,
                title=f"Alerte escalade WhatsApp -> {user.full_name} ({user.phone})",
                message=alert_text[:1000],
                status=wa_status,
                external_message_id=outbound_wamid,
                error_detail=err_detail,
            )
            db.add(wa_notif)
            db.flush()

            if is_live_wa and background_tasks is not None:
                bind = db.get_bind()
                session_factory = sessionmaker(autocommit=False, autoflush=False, bind=bind)
                background_tasks.add_task(
                    whatsapp_service.dispatch_whatsapp_and_update_status,
                    wa_notif.id,
                    user.phone,
                    alert_text,
                    session_factory,
                )
            channels_sent.append("whatsapp")

        notified.append(
            {
                "user_id": user.id,
                "full_name": user.full_name,
                "channels": channels_sent,
            }
        )

    if not notified:
        # Filet de sécurité : si aucun destinataire d'escalade n'est configuré, alerter les admins en IN_APP
        admins = [
            u
            for u in db.scalars(select(User).where(User.is_active.is_(True))).all()
            if "admin" in u.role_codes
        ]
        for admin_user in admins[:5]:
            db.add(
                Notification(
                    customer_id=customer.id,
                    channel=NotificationChannel.IN_APP,
                    title=f"{title} [Secours Admin: {admin_user.full_name}]",
                    message=alert_text[:1000],
                    status="envoye",
                )
            )
            notified.append(
                {
                    "user_id": admin_user.id,
                    "full_name": admin_user.full_name,
                    "channels": ["in_app_fallback"],
                }
            )

    if notified:
        db.commit()
    return notified


def escalate_to_human(
    db: Session,
    *,
    customer: Customer,
    reason: str,
    message: str,
    background_tasks: Any = None,
) -> dict[str, Any]:
    """Active la prise en charge humaine (silence du bot pendant 10 h) et alerte le personnel désigné."""
    now = datetime.now(timezone.utc)
    resume_hours = max(1, int(settings.WHATSAPP_HANDOFF_AUTO_RESUME_HOURS))
    auto_resume_at = now + timedelta(hours=resume_hours)

    handoff = get_active_handoff(db, customer.id)
    if handoff is None:
        handoff = AssistantHumanHandoff(
            customer_id=customer.id,
            reason=reason[:120],
            last_customer_message=message[:1000],
            status="active",
            escalated_at=now,
            auto_resume_at=auto_resume_at,
        )
        db.add(handoff)
    else:
        handoff.reason = reason[:120]
        handoff.last_customer_message = message[:1000]
        handoff.auto_resume_at = auto_resume_at
    db.commit()
    db.refresh(handoff)

    customer_label = f"{customer.first_name} {customer.last_name}".strip()
    alert_text = (
        f"Intervention humaine requise ({reason}). "
        f"Client : {customer_label} ({customer.phone}). "
        f"Message : {message[:400]}. "
        f"Répondre via '/atelier repondre {customer.phone} <message>' ou réactiver le bot via '/atelier rendre {customer.phone}'."
    )
    notified = _notify_escalation_recipients(
        db,
        customer=customer,
        title="Escalade humaine requise",
        alert_text=alert_text,
        background_tasks=background_tasks,
    )

    return {
        "handoff_id": handoff.id,
        "escalated": True,
        "auto_resume_at": handoff.auto_resume_at.isoformat(),
        "auto_resume_hours": resume_hours,
        "notified_recipients": notified,
    }


def relay_customer_message_during_handoff(
    db: Session,
    *,
    handoff: AssistantHumanHandoff,
    customer: Customer,
    message: str,
    background_tasks: Any = None,
) -> None:
    """Relaye un nouveau message client au personnel pendant que le bot reste silencieux."""
    handoff.last_customer_message = message[:1000]
    db.commit()
    customer_label = f"{customer.first_name} {customer.last_name}".strip()
    alert_text = (
        f"Nouveau message client (prise en charge humaine active). "
        f"Client : {customer_label} ({customer.phone}) : {message[:500]}"
    )
    _notify_escalation_recipients(
        db,
        customer=customer,
        title="Message client en attente humaine",
        alert_text=alert_text,
        background_tasks=background_tasks,
    )

