"""Schémas Pydantic du module dépenses opérationnelles."""

from datetime import date, datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field

class ExpenseCreate(BaseModel):
    category: str
    description: str
    amount: Decimal = Field(gt=0)
    expense_date: date
    notes: str | None = None


class ExpenseOut(ExpenseCreate):
    model_config = ConfigDict(from_attributes=True)
    id: int
    created_at: datetime


