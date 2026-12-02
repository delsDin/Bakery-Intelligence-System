"""Schémas Pydantic du module paiements, acomptes et soldes."""

from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field

from app.modules.payments.models import PaymentMethod, PaymentStatus

class PaymentCreate(BaseModel):
    order_id: int
    amount: Decimal = Field(gt=0)
    method: PaymentMethod
    status: PaymentStatus = PaymentStatus.CONFIRMED
    external_reference: str | None = None


class PaymentUpdate(BaseModel):
    status: PaymentStatus
    external_reference: str | None = None


class PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    reference: str
    order_id: int
    amount: Decimal
    method: PaymentMethod
    status: PaymentStatus
    external_reference: str | None
    paid_at: datetime


