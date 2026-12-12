from datetime import date

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.modules.procurement_finance.permissions import EXPENSES_MANAGE
from app.core.database import get_db
from app.core.modules import require_module
from app.models import AuditLog, Expense, User
from app.modules.procurement_finance.schemas import ExpenseCreate, ExpenseOut

router = APIRouter(prefix="/api/expenses", tags=["Dépenses"], dependencies=[Depends(require_module("procurement_finance"))])


@router.get("", response_model=list[ExpenseOut])
def list_expenses(
    category: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(EXPENSES_MANAGE)),
):
    stmt = select(Expense)
    if category:
        stmt = stmt.where(Expense.category == category)
    if date_from:
        stmt = stmt.where(Expense.expense_date >= date_from)
    if date_to:
        stmt = stmt.where(Expense.expense_date <= date_to)
    return list(
        db.scalars(stmt.order_by(Expense.expense_date.desc()).offset(skip).limit(limit)).all()
    )


@router.post("", response_model=ExpenseOut, status_code=status.HTTP_201_CREATED)
def create_expense(
    payload: ExpenseCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(EXPENSES_MANAGE)),
):
    expense = Expense(recorded_by_user_id=staff.id, **payload.model_dump())
    db.add(expense)
    db.flush()
    db.add(
        AuditLog(
            user_id=staff.id,
            action="create_expense",
            entity_type="expense",
            entity_id=str(expense.id),
            details=f"category={expense.category}, amount={expense.amount}",
        )
    )
    db.commit()
    db.refresh(expense)
    return expense
