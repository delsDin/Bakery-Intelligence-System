from collections import defaultdict
from datetime import date, datetime, time, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.database import get_db
from app.models import (
    Delivery,
    DeliveryStatus,
    Expense,
    Ingredient,
    Order,
    OrderChannel,
    OrderItem,
    OrderStatus,
    Payment,
    PaymentStatus,
    Product,
    User,
)

router = APIRouter(prefix="/api/analytics", tags=["Tableau de bord et Statistiques"])


@router.get("/dashboard")
def get_dashboard_kpis(
    date_from: date | None = None,
    date_to: date | None = None,
    channel: OrderChannel | None = None,
    status_filter: OrderStatus | None = Query(default=None, alias="status"),
    product_id: int | None = None,
    category_id: int | None = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "commercial", "stocks_finances")),
):
    now = datetime.now(timezone.utc)
    start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_of_month = start_of_day.replace(day=1)

    valid_statuses = [
        s for s in OrderStatus if s not in (OrderStatus.CANCELLED, OrderStatus.REFUSED)
    ]

    # Construction de la requête commandes filtrée (§4)
    orders_stmt = select(Order)
    if status_filter is not None:
        orders_stmt = orders_stmt.where(Order.status == status_filter)
    else:
        orders_stmt = orders_stmt.where(Order.status.in_(valid_statuses))

    if channel is not None:
        orders_stmt = orders_stmt.where(Order.channel == channel)
    if date_from is not None:
        dt_from = datetime.combine(date_from, time.min, tzinfo=timezone.utc)
        orders_stmt = orders_stmt.where(Order.created_at >= dt_from)
    if date_to is not None:
        dt_to = datetime.combine(date_to, time.max, tzinfo=timezone.utc)
        orders_stmt = orders_stmt.where(Order.created_at <= dt_to)

    if product_id is not None or category_id is not None:
        orders_stmt = orders_stmt.join(OrderItem, OrderItem.order_id == Order.id)
        if product_id is not None:
            orders_stmt = orders_stmt.where(OrderItem.product_id == product_id)
        if category_id is not None:
            orders_stmt = orders_stmt.join(Product, Product.id == OrderItem.product_id).where(
                Product.category_id == category_id
            )
        orders_stmt = orders_stmt.distinct()

    filtered_orders = list(db.scalars(orders_stmt).all())

    revenue_today = db.scalar(
        select(func.coalesce(func.sum(Order.total_amount), Decimal("0.00"))).where(
            Order.status.in_(valid_statuses),
            Order.created_at >= start_of_day,
        )
    )
    revenue_month = db.scalar(
        select(func.coalesce(func.sum(Order.total_amount), Decimal("0.00"))).where(
            Order.status.in_(valid_statuses),
            Order.created_at >= start_of_month,
        )
    )

    filtered_revenue = sum((o.total_amount for o in filtered_orders), Decimal("0.00"))
    pending_orders = sum(
        1
        for o in filtered_orders
        if o.status
        in (
            OrderStatus.NEW,
            OrderStatus.CONFIRMED,
            OrderStatus.PENDING_PRODUCTION,
            OrderStatus.IN_PREPARATION,
        )
    )
    customer_balance_due = sum((o.balance_due for o in filtered_orders), Decimal("0.00"))

    pending_deliveries = db.scalar(
        select(func.count(Delivery.id)).where(
            Delivery.status.in_([DeliveryStatus.PENDING, DeliveryStatus.ASSIGNED, DeliveryStatus.IN_TRANSIT])
        )
    ) or 0

    payments_stmt = select(func.coalesce(func.sum(Payment.amount), Decimal("0.00"))).where(
        Payment.status == PaymentStatus.CONFIRMED
    )
    if date_from is not None:
        payments_stmt = payments_stmt.where(
            Payment.paid_at >= datetime.combine(date_from, time.min, tzinfo=timezone.utc)
        )
    if date_to is not None:
        payments_stmt = payments_stmt.where(
            Payment.paid_at <= datetime.combine(date_to, time.max, tzinfo=timezone.utc)
        )
    payments_received = db.scalar(payments_stmt)

    expenses_stmt = select(func.coalesce(func.sum(Expense.amount), Decimal("0.00")))
    if date_from is not None:
        expenses_stmt = expenses_stmt.where(Expense.expense_date >= date_from)
    if date_to is not None:
        expenses_stmt = expenses_stmt.where(Expense.expense_date <= date_to)
    total_expenses = db.scalar(expenses_stmt)

    low_stock_count = db.scalar(
        select(func.count(Ingredient.id)).where(Ingredient.current_stock <= Ingredient.min_stock_alert)
    ) or 0

    # Agrégations produits (top ventes & top rentabilité) + évolution journalière
    product_stats: dict[str, dict] = {}
    sales_by_day: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))

    for order in filtered_orders:
        day_key = order.created_at.strftime("%Y-%m-%d")
        sales_by_day[day_key] += order.total_amount
        for item in order.items:
            if product_id is not None and item.product_id != product_id:
                continue
            entry = product_stats.setdefault(
                item.product_name,
                {
                    "product_name": item.product_name,
                    "units_sold": 0,
                    "revenue": Decimal("0.00"),
                    "production_cost": Decimal("0.00"),
                },
            )
            entry["units_sold"] += item.quantity
            entry["revenue"] += item.line_total
            entry["production_cost"] += item.unit_cost_snapshot * Decimal(item.quantity)

    enriched_products = [
        {
            "product_name": p["product_name"],
            "units_sold": p["units_sold"],
            "revenue": float(p["revenue"]),
            "production_cost": float(p["production_cost"]),
            "estimated_gross_margin": float(p["revenue"] - p["production_cost"]),
        }
        for p in product_stats.values()
    ]

    top_products = sorted(enriched_products, key=lambda x: x["revenue"], reverse=True)[:5]
    most_profitable_products = sorted(
        enriched_products, key=lambda x: x["estimated_gross_margin"], reverse=True
    )[:5]
    sales_evolution = [
        {"date": day, "revenue": float(amount)}
        for day, amount in sorted(sales_by_day.items())
    ]

    return {
        "revenue_today": float(revenue_today or 0),
        "revenue_month": float(revenue_month or 0),
        "filtered_revenue": float(filtered_revenue),
        "total_orders": len(filtered_orders),
        "pending_orders": pending_orders,
        "pending_deliveries": pending_deliveries,
        "payments_received": float(payments_received or 0),
        "customer_balance_due": float(customer_balance_due),
        "total_expenses": float(total_expenses or 0),
        "low_stock_alerts_count": low_stock_count,
        "top_products": top_products,
        "most_profitable_products": most_profitable_products,
        "sales_evolution": sales_evolution,
    }
