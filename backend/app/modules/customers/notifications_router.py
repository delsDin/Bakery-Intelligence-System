from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, require_permission
from app.modules.customers.permissions import NOTIFICATIONS_SEND
from app.core.database import get_db
from app.models import Customer, Notification, User
from app.modules.customers.schemas import NotificationCreate, NotificationOut

router = APIRouter(prefix="/api/notifications", tags=["Notifications"])


@router.get("/customer/mine", response_model=list[NotificationOut])
def list_my_notifications(
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    stmt = (
        select(Notification)
        .where(Notification.customer_id == customer.id)
        .order_by(Notification.id.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


@router.post("", response_model=NotificationOut, status_code=status.HTTP_201_CREATED)
def create_notification(
    payload: NotificationCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(NOTIFICATIONS_SEND)),
):
    notification = Notification(**payload.model_dump())
    db.add(notification)
    db.commit()
    db.refresh(notification)
    return notification
