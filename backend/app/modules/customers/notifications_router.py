"""Routeur REST de gestion, envoi multi-canaux et reprise des notifications.

Expose la consultation des notifications client, le suivi back-office filtrable
(permission customers:notifications:read), l'état opérationnel des canaux,
l'envoi manuel limité en débit (customers:notifications:send) avec vérification
FK et la relance des notifications en échec.
"""

from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, require_permission
from app.core.database import get_db
from app.core.rate_limit import notification_send_rate_limiter
from app.models import AuditLog, Customer, Notification, NotificationChannel, Order, User
from app.modules.customers import notification_service
from app.modules.customers.models import NotificationStatus
from app.modules.customers.permissions import NOTIFICATIONS_READ, NOTIFICATIONS_SEND
from app.modules.customers.schemas import NotificationCreate, NotificationOut

router = APIRouter(prefix="/api/notifications", tags=["Notifications"])


class NotificationChannelsStatusOut(BaseModel):
    """État opérationnel des canaux de notification (sans exposition de secrets)."""

    in_app: dict[str, Any]
    email: dict[str, Any]
    sms: dict[str, Any]
    whatsapp: dict[str, Any]


@router.get("/customer/mine", response_model=list[NotificationOut])
def list_my_notifications(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Retourne l'historique paginé des notifications du client connecté."""
    stmt = (
        select(Notification)
        .where(Notification.customer_id == customer.id)
        .order_by(Notification.id.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


@router.get("/channels-status", response_model=NotificationChannelsStatusOut)
def get_notification_channels_status(
    _: User = Depends(require_permission(NOTIFICATIONS_READ)),
):
    """Retourne l'état d'activation et de configuration de chaque canal d'envoi."""
    return notification_service.get_channels_status()


@router.get("", response_model=list[NotificationOut])
def list_notifications(
    response: Response,
    channel: NotificationChannel | None = None,
    status_filter: NotificationStatus | None = Query(default=None, alias="status"),
    customer_id: int | None = None,
    order_id: int | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(NOTIFICATIONS_READ)),
):
    """Liste paginée et filtrable des notifications (en-tête X-Total-Count ; notifications staff réservées aux admins)."""
    stmt = select(Notification)
    if "admin" not in current_user.role_codes:
        stmt = stmt.where(Notification.customer_id.is_not(None))
    if channel is not None:
        stmt = stmt.where(Notification.channel == channel)
    if status_filter is not None:
        stmt = stmt.where(Notification.status == status_filter.value)
    if customer_id is not None:
        stmt = stmt.where(Notification.customer_id == customer_id)
    if order_id is not None:
        stmt = stmt.where(Notification.order_id == order_id)
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    response.headers["X-Total-Count"] = str(total)
    return list(db.scalars(stmt.order_by(Notification.id.desc()).offset(skip).limit(limit)).all())


@router.post("", response_model=NotificationOut, status_code=status.HTTP_201_CREATED)
def create_notification(
    payload: NotificationCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(NOTIFICATIONS_SEND)),
):
    """Crée et distribue une notification manuelle sous limite de débit, contrôle FK et AuditLog."""
    rate_key = f"notif_send:{staff.id}"
    notification_send_rate_limiter.check(
        rate_key,
        detail="Limite de débit atteinte pour l'envoi manuel de notifications. Réessayez dans une minute.",
    )
    if payload.customer_id is not None and db.get(Customer, payload.customer_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client introuvable")
    if payload.order_id is not None and db.get(Order, payload.order_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande introuvable")

    notification_send_rate_limiter.record_failure(rate_key)
    notif = notification_service.send_notification(
        db=db,
        channel=payload.channel,
        title=payload.title,
        message=payload.message,
        customer_id=payload.customer_id,
        order_id=payload.order_id,
        background_tasks=background_tasks,
    )
    db.add(
        AuditLog(
            user_id=staff.id,
            action="send_notification_manual",
            entity_type="notification",
            entity_id=str(notif.id),
            details=f"channel={notif.channel.value}, customer_id={notif.customer_id}",
        )
    )
    db.commit()
    db.refresh(notif)
    return notif


@router.post("/{notification_id}/retry", response_model=NotificationOut)
def retry_notification(
    notification_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(NOTIFICATIONS_SEND)),
):
    """Relance l'envoi d'une notification marquée en échec sous limite de débit, cloisonnement staff et AuditLog."""
    rate_key = f"notif_send:{staff.id}"
    notification_send_rate_limiter.check(
        rate_key,
        detail="Limite de débit atteinte pour l'envoi manuel de notifications. Réessayez dans une minute.",
    )
    notification_send_rate_limiter.record_failure(rate_key)
    notif = notification_service.retry_failed_notification(
        db=db,
        notification_id=notification_id,
        background_tasks=background_tasks,
        is_admin=("admin" in staff.role_codes),
    )
    db.add(
        AuditLog(
            user_id=staff.id,
            action="retry_notification",
            entity_type="notification",
            entity_id=str(notif.id),
            details=f"channel={notif.channel.value}, status={notif.status}, retry_count={notif.retry_count}",
        )
    )
    db.commit()
    db.refresh(notif)
    return notif
