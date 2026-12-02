"""Service analytique et prédictif pour l'aide à la décision commerciale.

Implémente les cinq algorithmes d'exploitation des données de l'atelier :
segmentation RFM des clients, prévision des ventes par produit, prévision des
besoins en matières premières, recommandations de produits complémentaires par
analyse de panier et évaluation comparative de la performance des promotions.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import (
    Customer,
    CustomerSegment,
    Ingredient,
    Order,
    OrderStatus,
    Product,
    Promotion,
    SalesForecast,
)

EXCLUDED_ORDER_STATUSES: tuple[OrderStatus, ...] = (OrderStatus.CANCELLED, OrderStatus.REFUSED)


def _ensure_aware(dt: datetime) -> datetime:
    """Normalise un horodatage naïf en UTC."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _score_recency(days: int) -> int:
    """Attribue un score de récence de 1 (ancien) à 5 (très récent)."""
    if days <= 7:
        return 5
    if days <= 21:
        return 4
    if days <= 45:
        return 3
    if days <= 90:
        return 2
    return 1


def _score_frequency(count: int) -> int:
    """Attribue un score de fréquence de 1 à 5 selon le nombre de commandes."""
    if count >= 10:
        return 5
    if count >= 5:
        return 4
    if count >= 3:
        return 3
    if count >= 2:
        return 2
    return 1


def _score_monetary(amount: Decimal, max_amount: Decimal) -> int:
    """Attribue un score monétaire de 1 à 5 proportionnel au meilleur client."""
    if max_amount <= Decimal("0.00") or amount <= Decimal("0.00"):
        return 1
    ratio = amount / max_amount
    if ratio >= Decimal("0.80"):
        return 5
    if ratio >= Decimal("0.60"):
        return 4
    if ratio >= Decimal("0.40"):
        return 3
    if ratio >= Decimal("0.20"):
        return 2
    return 1


def _classify_rfm_segment(r_score: int, f_score: int, m_score: int) -> str:
    """Détermine le libellé du segment marketing à partir des scores R, F et M."""
    if r_score >= 4 and f_score >= 4 and m_score >= 4:
        return "Champions"
    if r_score >= 3 and f_score >= 3:
        return "Fideles"
    if r_score >= 4 and f_score <= 2:
        return "A potentiel"
    if r_score <= 2 and f_score >= 2:
        return "A risque"
    return "Inactifs"


def compute_rfm_segments(
    db: Session,
    segment_filter: str | None = None,
    persist: bool = True,
) -> list[dict[str, Any]]:
    """Calcule la segmentation RFM de tous les clients ayant au moins une commande valide."""
    now = datetime.now(timezone.utc)
    orders = list(
        db.scalars(select(Order).where(Order.status.notin_(EXCLUDED_ORDER_STATUSES))).all()
    )
    if not orders:
        return []

    stats_by_customer: dict[int, dict[str, Any]] = {}
    for order in orders:
        order_dt = _ensure_aware(order.created_at)
        entry = stats_by_customer.setdefault(
            order.customer_id,
            {"last_order": order_dt, "frequency": 0, "monetary": Decimal("0.00")},
        )
        if order_dt > entry["last_order"]:
            entry["last_order"] = order_dt
        entry["frequency"] += 1
        entry["monetary"] += order.total_amount

    max_monetary = max((v["monetary"] for v in stats_by_customer.values()), default=Decimal("0.00"))
    results: list[dict[str, Any]] = []

    for customer_id, data in stats_by_customer.items():
        customer = db.get(Customer, customer_id)
        if customer is None:
            continue
        recency_days = max(0, (now - data["last_order"]).days)
        r_score = _score_recency(recency_days)
        f_score = _score_frequency(data["frequency"])
        m_score = _score_monetary(data["monetary"], max_monetary)
        label = _classify_rfm_segment(r_score, f_score, m_score)

        if persist:
            existing = db.scalar(
                select(CustomerSegment).where(CustomerSegment.customer_id == customer_id)
            )
            if existing is None:
                db.add(
                    CustomerSegment(
                        customer_id=customer_id,
                        recency_days=recency_days,
                        frequency_count=data["frequency"],
                        monetary_total=data["monetary"].quantize(Decimal("0.01")),
                        r_score=r_score,
                        f_score=f_score,
                        m_score=m_score,
                        segment_label=label,
                        computed_at=now,
                    )
                )
            else:
                existing.recency_days = recency_days
                existing.frequency_count = data["frequency"]
                existing.monetary_total = data["monetary"].quantize(Decimal("0.01"))
                existing.r_score = r_score
                existing.f_score = f_score
                existing.m_score = m_score
                existing.segment_label = label
                existing.computed_at = now

        if segment_filter is None or label.lower() == segment_filter.lower():
            results.append(
                {
                    "customer_id": customer_id,
                    "customer_name": f"{customer.first_name} {customer.last_name}",
                    "phone": customer.phone,
                    "recency_days": recency_days,
                    "frequency_count": data["frequency"],
                    "monetary_total": float(data["monetary"]),
                    "r_score": r_score,
                    "f_score": f_score,
                    "m_score": m_score,
                    "segment_label": label,
                }
            )

    if persist:
        db.commit()

    return sorted(results, key=lambda item: (item["monetary_total"], item["frequency_count"]), reverse=True)


def _linear_trend_daily_prediction(daily_values: list[float]) -> float:
    """Estime la demande journalière future via moyenne pondérée et tendance linéaire amortie."""
    n = len(daily_values)
    if n == 0:
        return 0.0
    if n == 1:
        return max(0.0, daily_values[0])

    # Moyenne pondérée privilégiant les jours les plus récents
    weights = list(range(1, n + 1))
    weighted_avg = sum(v * w for v, w in zip(daily_values, weights)) / sum(weights)

    # Régression linéaire simple sur l'indice de jour avec amortissement de la pente
    x_mean = (n - 1) / 2.0
    y_mean = sum(daily_values) / n
    denom = sum((i - x_mean) ** 2 for i in range(n))
    slope = sum((i - x_mean) * (daily_values[i] - y_mean) for i in range(n)) / denom if denom > 0 else 0.0

    projected_daily = weighted_avg + (0.5 * slope)
    return max(0.0, projected_daily)


def forecast_product_sales(
    db: Session,
    horizon_days: int = 7,
    product_id: int | None = None,
    persist: bool = True,
) -> list[dict[str, Any]]:
    """Prévoit les ventes (unités et CA) par produit sur un horizon donné en jours."""
    now = datetime.now(timezone.utc)
    lookback_start = now - timedelta(days=90)

    orders = list(
        db.scalars(
            select(Order).where(
                Order.status.notin_(EXCLUDED_ORDER_STATUSES),
                Order.created_at >= lookback_start,
            )
        ).all()
    )
    if not orders:
        return []

    # Agrégation des ventes journalières par produit
    daily_units_by_product: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    revenue_by_product: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
    units_by_product: dict[int, int] = defaultdict(int)
    all_dates: list[datetime] = []

    for order in orders:
        dt = _ensure_aware(order.created_at)
        all_dates.append(dt)
        day_key = dt.strftime("%Y-%m-%d")
        for item in order.items:
            if item.product_id is None:
                continue
            if product_id is not None and item.product_id != product_id:
                continue
            daily_units_by_product[item.product_id][day_key] += item.quantity
            revenue_by_product[item.product_id] += item.line_total
            units_by_product[item.product_id] += item.quantity

    if not daily_units_by_product:
        return []

    first_day = min(all_dates).date()
    last_day = max(max(all_dates).date(), now.date())
    observed_days = max(1, (last_day - first_day).days + 1)

    if observed_days >= 30:
        confidence = "high"
    elif observed_days >= 7:
        confidence = "medium"
    else:
        confidence = "low"

    day_keys = [(first_day + timedelta(days=offset)).strftime("%Y-%m-%d") for offset in range(observed_days)]
    results: list[dict[str, Any]] = []

    for pid, day_map in daily_units_by_product.items():
        product = db.get(Product, pid)
        if product is None or not product.is_active:
            continue

        series = [float(day_map.get(dk, 0)) for dk in day_keys]
        daily_pred = _linear_trend_daily_prediction(series)
        predicted_units = Decimal(str(round(daily_pred * horizon_days, 2))).quantize(Decimal("0.01"))

        avg_unit_price = (
            revenue_by_product[pid] / Decimal(units_by_product[pid])
            if units_by_product[pid] > 0
            else product.base_price
        )
        predicted_revenue = (predicted_units * avg_unit_price).quantize(Decimal("0.01"))

        if persist:
            db.execute(
                delete(SalesForecast).where(
                    SalesForecast.product_id == pid,
                    SalesForecast.horizon_days == horizon_days,
                )
            )
            db.add(
                SalesForecast(
                    product_id=pid,
                    horizon_days=horizon_days,
                    predicted_units=predicted_units,
                    predicted_revenue=predicted_revenue,
                    confidence_level=confidence,
                    computed_at=now,
                )
            )

        results.append(
            {
                "product_id": pid,
                "product_name": product.name,
                "horizon_days": horizon_days,
                "observed_days": observed_days,
                "predicted_units": float(predicted_units),
                "predicted_revenue": float(predicted_revenue),
                "confidence_level": confidence,
            }
        )

    if persist:
        db.commit()

    return sorted(results, key=lambda r: r["predicted_revenue"], reverse=True)


def forecast_ingredient_needs(db: Session, horizon_days: int = 7) -> list[dict[str, Any]]:
    """Estime les besoins futurs en matières premières à partir des prévisions de ventes et recettes."""
    sales_preds = forecast_product_sales(db, horizon_days=horizon_days, persist=False)
    if not sales_preds:
        return []

    required_by_ing: dict[int, Decimal] = defaultdict(lambda: Decimal("0.000"))
    for pred in sales_preds:
        product = db.get(Product, pred["product_id"])
        if product is None or product.recipe is None or product.recipe.yield_quantity <= 0:
            continue
        units_dec = Decimal(str(pred["predicted_units"]))
        factor = units_dec / Decimal(product.recipe.yield_quantity)
        for recipe_item in product.recipe.items:
            qty = (recipe_item.quantity * factor).quantize(Decimal("0.001"))
            required_by_ing[recipe_item.ingredient_id] += qty

    results: list[dict[str, Any]] = []
    for ing_id, predicted_qty in required_by_ing.items():
        ingredient = db.get(Ingredient, ing_id)
        if ingredient is None:
            continue
        to_buy = max(Decimal("0.000"), predicted_qty - ingredient.current_stock).quantize(Decimal("0.001"))
        estimated_cost = (to_buy * ingredient.unit_cost).quantize(Decimal("0.01"))
        results.append(
            {
                "ingredient_id": ingredient.id,
                "ingredient_name": ingredient.name,
                "unit": ingredient.unit,
                "horizon_days": horizon_days,
                "predicted_quantity": float(predicted_qty),
                "current_stock": float(ingredient.current_stock),
                "recommended_purchase_quantity": float(to_buy),
                "estimated_purchase_cost": float(estimated_cost),
            }
        )

    return sorted(results, key=lambda r: (r["recommended_purchase_quantity"], r["predicted_quantity"]), reverse=True)


def recommend_complementary_products(
    db: Session,
    product_id: int,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Suggère des produits complémentaires par analyse de co-occurrence de panier."""
    target_product = db.get(Product, product_id)
    if target_product is None or not target_product.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")

    orders = list(
        db.scalars(select(Order).where(Order.status.notin_(EXCLUDED_ORDER_STATUSES))).all()
    )
    total_orders = len(orders)
    if total_orders == 0:
        return []

    target_orders_count = 0
    product_order_counts: dict[int, int] = defaultdict(int)
    co_occurrences: dict[int, int] = defaultdict(int)

    for order in orders:
        pids_in_order = {item.product_id for item in order.items if item.product_id is not None}
        for pid in pids_in_order:
            product_order_counts[pid] += 1
        if product_id in pids_in_order:
            target_orders_count += 1
            for other_pid in pids_in_order:
                if other_pid != product_id:
                    co_occurrences[other_pid] += 1

    if target_orders_count == 0 or not co_occurrences:
        return []

    recommendations: list[dict[str, Any]] = []
    for other_pid, co_count in co_occurrences.items():
        other_product = db.get(Product, other_pid)
        if other_product is None or not other_product.is_active or not other_product.is_available:
            continue
        confidence = co_count / target_orders_count
        support_other = product_order_counts[other_pid] / total_orders
        lift = confidence / support_other if support_other > 0 else 0.0
        recommendations.append(
            {
                "product_id": other_product.id,
                "product_name": other_product.name,
                "base_price": float(other_product.base_price),
                "image_url": other_product.image_url,
                "co_occurrence_count": co_count,
                "confidence": round(confidence, 4),
                "lift": round(lift, 4),
            }
        )

    recommendations.sort(key=lambda r: (r["co_occurrence_count"], r["lift"]), reverse=True)
    return recommendations[:limit]


def evaluate_promotions_performance(db: Session) -> dict[str, Any]:
    """Compare la performance commerciale et la marge nette des campagnes promotionnelles."""
    orders = list(
        db.scalars(select(Order).where(Order.status.notin_(EXCLUDED_ORDER_STATUSES))).all()
    )
    non_promo_orders = [o for o in orders if o.promotion_id is None]
    baseline_aov = (
        sum((o.total_amount for o in non_promo_orders), Decimal("0.00")) / Decimal(len(non_promo_orders))
        if non_promo_orders
        else Decimal("0.00")
    )

    orders_by_promo: dict[int, list[Order]] = defaultdict(list)
    for o in orders:
        if o.promotion_id is not None:
            orders_by_promo[o.promotion_id].append(o)

    promotions = list(db.scalars(select(Promotion).order_by(Promotion.id.desc())).all())
    campaigns: list[dict[str, Any]] = []

    for promo in promotions:
        promo_orders = orders_by_promo.get(promo.id, [])
        count = len(promo_orders)
        total_sales = sum((o.total_amount for o in promo_orders), Decimal("0.00"))
        total_discount = sum((o.discount_amount for o in promo_orders), Decimal("0.00"))
        total_prod_cost = sum(
            (item.unit_cost_snapshot * Decimal(item.quantity) for o in promo_orders for item in o.items),
            Decimal("0.00"),
        )
        net_product_revenue = sum((o.subtotal_amount - o.discount_amount for o in promo_orders), Decimal("0.00"))
        gross_margin = net_product_revenue - total_prod_cost
        promo_aov = total_sales / Decimal(count) if count > 0 else Decimal("0.00")
        aov_uplift_pct = (
            ((promo_aov - baseline_aov) / baseline_aov) * Decimal("100")
            if baseline_aov > Decimal("0.00") and count > 0
            else Decimal("0.00")
        )

        campaigns.append(
            {
                "promotion_id": promo.id,
                "name": promo.name,
                "code": promo.code,
                "is_active": promo.is_active,
                "orders_count": count,
                "total_sales": float(total_sales),
                "total_discount_given": float(total_discount),
                "estimated_gross_margin": float(gross_margin),
                "avg_order_value": float(promo_aov.quantize(Decimal("0.01"))),
                "aov_uplift_pct": float(aov_uplift_pct.quantize(Decimal("0.01"))),
            }
        )

    return {
        "baseline_non_promo_orders": len(non_promo_orders),
        "baseline_avg_order_value": float(baseline_aov.quantize(Decimal("0.01"))),
        "campaigns": campaigns,
    }

