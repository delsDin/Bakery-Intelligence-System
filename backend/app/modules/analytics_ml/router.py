"""Routeur REST du tableau de bord analytique et des exports CSV/Excel.

Fournit les indicateurs clés d'activité filtrables par période, canal, statut,
produit ou catégorie, ainsi que les exports téléchargeables des commandes, de
la rentabilité par produit et des dépenses.
"""

from collections import defaultdict
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.database import get_db
from app.core.modules import require_module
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
from app.modules.analytics_ml import export_service, ml_service
from app.modules.analytics_ml.schemas import (
    DashboardKpisOut,
    DataReadinessOut,
    EvaluateForecastsOut,
    ForecastAccuracyReportOut,
    IngredientForecastOut,
    PromotionsEvaluationOut,
    RefreshForecastsOut,
    RefreshSegmentsOut,
    RfmSegmentOut,
    SalesForecastHistoryOut,
    SalesForecastOut,
)
from app.modules.analytics_ml.permissions import (
    ANALYTICS_DASHBOARD_READ,
    ANALYTICS_EXPORTS_FINANCE_READ,
    ANALYTICS_EXPORTS_ORDERS_READ,
    ANALYTICS_FORECASTS_INGREDIENTS_READ,
    ANALYTICS_FORECASTS_SALES_READ,
    ANALYTICS_ML_REFRESH,
    ANALYTICS_PROMOTIONS_READ,
    ANALYTICS_SEGMENTS_READ,
)

router = APIRouter(prefix="/api/analytics", tags=["Tableau de Bord et Analytique"], dependencies=[Depends(require_module("analytics_ml"))])

EXPORT_OPENAPI_RESPONSES: dict[int | str, dict[str, object]] = {
    200: {
        "description": "Fichier CSV ou Excel téléchargeable",
        "content": {
            "text/csv": {"schema": {"type": "string", "format": "binary"}},
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {
                "schema": {"type": "string", "format": "binary"}
            },
        },
    }
}


def _build_export_response(
    export_format: Literal["csv", "xlsx"],
    base_filename: str,
    sheet_title: str,
    headers: list[str],
    rows: list[list],
) -> Response:
    """Construit une réponse HTTP de téléchargement en CSV ou Excel."""
    if export_format == "xlsx":
        content = export_service.serialize_to_xlsx(sheet_title, headers, rows)
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = f"{base_filename}.xlsx"
    else:
        content = export_service.serialize_to_csv(headers, rows)
        media_type = "text/csv; charset=utf-8"
        filename = f"{base_filename}.csv"

    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/dashboard", response_model=DashboardKpisOut)
def get_dashboard_kpis(
    date_from: date | None = None,
    date_to: date | None = None,
    channel: OrderChannel | None = None,
    status_filter: OrderStatus | None = Query(default=None, alias="status"),
    product_id: int | None = None,
    category_id: int | None = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_DASHBOARD_READ)),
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


@router.get("/exports/orders", response_class=Response, responses=EXPORT_OPENAPI_RESPONSES)
def export_orders(
    export_format: Literal["csv", "xlsx"] = Query(default="csv", alias="format"),
    date_from: date | None = None,
    date_to: date | None = None,
    channel: OrderChannel | None = None,
    status_filter: OrderStatus | None = Query(default=None, alias="status"),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_EXPORTS_ORDERS_READ)),
):
    """Exporte les commandes filtrées au format CSV ou Excel."""
    headers, rows = export_service.build_orders_dataset(
        db=db,
        date_from=date_from,
        date_to=date_to,
        channel=channel,
        status_filter=status_filter,
    )
    return _build_export_response(export_format, "commandes", "Commandes", headers, rows)


@router.get("/exports/profitability", response_class=Response, responses=EXPORT_OPENAPI_RESPONSES)
def export_profitability(
    export_format: Literal["csv", "xlsx"] = Query(default="csv", alias="format"),
    date_from: date | None = None,
    date_to: date | None = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_EXPORTS_FINANCE_READ)),
):
    """Exporte la rentabilité estimée par produit au format CSV ou Excel."""
    headers, rows = export_service.build_profitability_dataset(
        db=db,
        date_from=date_from,
        date_to=date_to,
    )
    return _build_export_response(export_format, "rentabilite_produits", "Rentabilite", headers, rows)


@router.get("/exports/expenses", response_class=Response, responses=EXPORT_OPENAPI_RESPONSES)
def export_expenses(
    export_format: Literal["csv", "xlsx"] = Query(default="csv", alias="format"),
    date_from: date | None = None,
    date_to: date | None = None,
    category: str | None = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_EXPORTS_FINANCE_READ)),
):
    """Exporte les dépenses opérationnelles au format CSV ou Excel."""
    headers, rows = export_service.build_expenses_dataset(
        db=db,
        date_from=date_from,
        date_to=date_to,
        category=category,
    )
    return _build_export_response(export_format, "depenses", "Depenses", headers, rows)


@router.get("/segments", response_model=list[RfmSegmentOut])
def get_customer_rfm_segments(
    segment: str | None = Query(default=None, description="Filtrer par segment RFM"),
    churn_only: bool = Query(default=False, description="Afficher uniquement les alertes de migration à risque"),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_SEGMENTS_READ)),
):
    """Calcule en lecture seule et retourne la segmentation RFM des clients."""
    return ml_service.compute_rfm_segments(
        db=db,
        segment_filter=segment,
        churn_only=churn_only,
        persist=False,
    )


@router.post("/segments/refresh", response_model=RefreshSegmentsOut)
def refresh_customer_rfm_segments(
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_ML_REFRESH)),
):
    """Recalcule et persiste les segments RFM dans la table customer_segments."""
    segments = ml_service.compute_rfm_segments(db=db, segment_filter=None, persist=True)
    return {"segments_updated": len(segments)}


@router.get("/forecasts/sales", response_model=list[SalesForecastOut])
def get_sales_forecasts(
    horizon_days: int = Query(default=7, ge=1, le=90),
    product_id: int | None = None,
    exclude_promo_spikes: bool = Query(default=True, description="Isoler les pics promotionnels de la demande organique"),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_FORECASTS_SALES_READ)),
):
    """Prévoit en lecture seule la demande et le chiffre d'affaires par produit."""
    return ml_service.forecast_product_sales(
        db=db,
        horizon_days=horizon_days,
        product_id=product_id,
        persist=False,
        exclude_promo_spikes=exclude_promo_spikes,
    )


@router.post("/forecasts/sales/refresh", response_model=RefreshForecastsOut)
def refresh_sales_forecasts(
    horizon_days: int = Query(default=7, ge=1, le=90),
    exclude_promo_spikes: bool = Query(default=True),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_ML_REFRESH)),
):
    """Recalcule et persiste les prévisions de ventes dans la table sales_forecasts."""
    forecasts = ml_service.forecast_product_sales(
        db=db,
        horizon_days=horizon_days,
        product_id=None,
        persist=True,
        exclude_promo_spikes=exclude_promo_spikes,
    )
    return {"forecasts_updated": len(forecasts), "horizon_days": horizon_days}


@router.post("/forecasts/evaluate", response_model=EvaluateForecastsOut)
def evaluate_sales_forecasts(
    product_id: int | None = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_ML_REFRESH)),
):
    """Évalue les prévisions échues en les comparant aux ventes réellement constatées."""
    return ml_service.evaluate_matured_forecasts(db=db, product_id=product_id, persist=True)


@router.get("/forecasts/accuracy", response_model=ForecastAccuracyReportOut)
def get_sales_forecast_accuracy(
    product_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_FORECASTS_SALES_READ)),
):
    """Retourne le rapport de précision prévu vs réalisé (MAE, MAPE et biais moyen)."""
    return ml_service.get_forecast_accuracy_report(db=db, product_id=product_id, limit=limit)


@router.get("/forecasts/history", response_model=list[SalesForecastHistoryOut])
def get_sales_forecast_history(
    product_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_FORECASTS_SALES_READ)),
):
    """Retourne l'historique des prévisions persistées et leurs métriques MAE/MAPE."""
    return ml_service.list_forecast_history(db=db, product_id=product_id, limit=limit)


@router.get("/forecasts/ingredients", response_model=list[IngredientForecastOut])
def get_ingredient_forecasts(
    horizon_days: int = Query(default=7, ge=1, le=90),
    safety_margin_pct: float = Query(default=10.0, ge=0.0, le=50.0),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_FORECASTS_INGREDIENTS_READ)),
):
    """Prévoit les besoins en matières premières avec pertes historiques et marge de sécurité."""
    return ml_service.forecast_ingredient_needs(
        db=db,
        horizon_days=horizon_days,
        safety_margin_pct=Decimal(str(safety_margin_pct)),
    )


@router.get("/promotions", response_model=PromotionsEvaluationOut)
def get_promotions_evaluation(
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_PROMOTIONS_READ)),
):
    """Évalue la performance, la marge nette et l'impact panier moyen des promotions."""
    return ml_service.evaluate_promotions_performance(db=db)


@router.get("/data-readiness", response_model=DataReadinessOut)
def get_ml_data_readiness(
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ANALYTICS_SEGMENTS_READ)),
):
    """Vérifie le niveau de collecte des données avant d'entraîner des modèles ML avancés."""
    return ml_service.compute_data_readiness(db=db)
