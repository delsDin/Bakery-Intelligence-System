"""Service analytique et prédictif pour l'aide à la décision commerciale.

Implémente la segmentation RFM avec détection de migration et d'attrition, la
prévision des ventes avec saisonnalité hebdomadaire, backtesting (MAE/MAPE) et
historisation, la prévision matières premières incluant pertes et marge de
sécurité, les recommandations produit et client avec gestion du démarrage à
froid, ainsi que l'évaluation comparative des promotions.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Customer,
    CustomerFavorite,
    CustomerSegment,
    Ingredient,
    Order,
    OrderStatus,
    Product,
    Promotion,
    SalesForecast,
    ShopSettings,
    StockMovement,
    StockMovementType,
    UserBehaviorEvent,
)

EXCLUDED_ORDER_STATUSES: tuple[OrderStatus, ...] = (OrderStatus.CANCELLED, OrderStatus.REFUSED)
HIGH_VALUE_SEGMENTS: frozenset[str] = frozenset({"Champions", "Fideles"})
AT_RISK_SEGMENTS: frozenset[str] = frozenset({"A risque", "Inactifs"})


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
    churn_only: bool = False,
    persist: bool = True,
) -> list[dict[str, Any]]:
    """Calcule la segmentation RFM et détecte les migrations vers des segments à risque."""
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

        existing = db.scalar(
            select(CustomerSegment).where(CustomerSegment.customer_id == customer_id)
        )
        if existing is not None:
            segment_changed = existing.segment_label != label
            previous_label = existing.segment_label if segment_changed else existing.previous_segment_label
        else:
            segment_changed = False
            previous_label = None

        churn_alert = (previous_label in HIGH_VALUE_SEGMENTS) and (label in AT_RISK_SEGMENTS)

        if persist:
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
                        previous_segment_label=None,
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
                existing.previous_segment_label = previous_label
                existing.segment_label = label
                existing.computed_at = now

        if segment_filter is not None and label.lower() != segment_filter.lower():
            continue
        if churn_only and not churn_alert:
            continue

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
                "previous_segment_label": previous_label,
                "segment_changed": segment_changed,
                "churn_alert": churn_alert,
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

    weights = list(range(1, n + 1))
    weighted_avg = sum(v * w for v, w in zip(daily_values, weights)) / sum(weights)

    x_mean = (n - 1) / 2.0
    y_mean = sum(daily_values) / n
    denom = sum((i - x_mean) ** 2 for i in range(n))
    slope = sum((i - x_mean) * (daily_values[i] - y_mean) for i in range(n)) / denom if denom > 0 else 0.0

    projected_daily = weighted_avg + (0.5 * slope)
    return max(0.0, projected_daily)


def _compute_weekday_factors(dates: list[date], values: list[float]) -> dict[int, float]:
    """Calcule les coefficients de saisonnalité par jour de la semaine (lundi=0 à dimanche=6)."""
    overall_avg = sum(values) / len(values) if values else 0.0
    if len(values) < 14 or overall_avg <= 0.0:
        return {wd: 1.0 for wd in range(7)}

    totals_by_wd: dict[int, list[float]] = defaultdict(list)
    for dt, val in zip(dates, values):
        totals_by_wd[dt.weekday()].append(val)

    factors: dict[int, float] = {}
    for wd in range(7):
        wd_vals = totals_by_wd.get(wd)
        if not wd_vals:
            factors[wd] = 1.0
        else:
            raw_factor = (sum(wd_vals) / len(wd_vals)) / overall_avg
            factors[wd] = min(2.0, max(0.5, raw_factor))
    return factors


def _compute_backtest_metrics(dates: list[date], values: list[float]) -> tuple[Decimal | None, Decimal | None]:
    """Évalue la précision du modèle par validation glissante sur les derniers jours observés."""
    n = len(values)
    if n < 7:
        return None, None

    eval_window = min(7, n // 3)
    abs_errors: list[float] = []
    pct_errors: list[float] = []

    for idx in range(n - eval_window, n):
        prefix_dates = dates[:idx]
        prefix_values = values[:idx]
        base_pred = _linear_trend_daily_prediction(prefix_values)
        wd_factors = _compute_weekday_factors(prefix_dates, prefix_values)
        pred = base_pred * wd_factors[dates[idx].weekday()]
        actual = values[idx]
        abs_errors.append(abs(actual - pred))
        if actual > 0:
            pct_errors.append(abs(actual - pred) / actual * 100.0)

    mae = Decimal(str(round(sum(abs_errors) / len(abs_errors), 4))).quantize(Decimal("0.0001"))
    mape = (
        Decimal(str(round(sum(pct_errors) / len(pct_errors), 2))).quantize(Decimal("0.01"))
        if pct_errors
        else None
    )
    return mae, mape


def _compute_naive_baseline_mae(values: list[float]) -> Decimal | None:
    """Calcule la MAE d'une baseline naïve de persistance (prédiction = valeur de la veille)."""
    n = len(values)
    if n < 7:
        return None
    eval_window = min(7, n // 3)
    errors = [abs(values[idx] - values[idx - 1]) for idx in range(n - eval_window, n)]
    if not errors:
        return None
    return Decimal(str(round(sum(errors) / len(errors), 4))).quantize(Decimal("0.0001"))


def _classify_forecast_reliability(
    observed_days: int,
    mae: Decimal | None,
    mape: Decimal | None,
    baseline_mae: Decimal | None,
) -> tuple[str, bool | None, str | None]:
    """Qualifie la fiabilité opérationnelle d'une prévision avant recommandation."""
    beats_naive = (
        bool(mae <= baseline_mae) if (mae is not None and baseline_mae is not None) else None
    )
    if observed_days < 7:
        return (
            "insuffisant",
            beats_naive,
            "Historique insuffisant (< 7 jours) : prévision indicative uniquement.",
        )
    if observed_days < 14 or (mape is not None and mape > Decimal("40")):
        return (
            "faible",
            beats_naive,
            "Fiabilité faible : collectez davantage d'historique avant d'automatiser les décisions.",
        )
    if observed_days < 28 or (mape is not None and mape > Decimal("20")) or beats_naive is False:
        return (
            "moyenne",
            beats_naive,
            None,
        )
    return ("elevee", beats_naive, None)


def _load_workshop_closures(db: Session) -> tuple[set[int], set[date]]:
    """Charge les jours hebdomadaires et dates exceptionnelles de fermeture atelier."""
    cfg = db.get(ShopSettings, 1)
    if cfg is None:
        return set(), set()

    closed_weekdays: set[int] = set()
    if cfg.closed_weekdays:
        for token in cfg.closed_weekdays.split(","):
            raw = token.strip()
            if raw.isdigit() and 0 <= int(raw) <= 6:
                closed_weekdays.add(int(raw))

    closed_dates: set[date] = set()
    if cfg.closed_dates:
        for token in cfg.closed_dates.split(","):
            raw = token.strip()
            if not raw:
                continue
            try:
                closed_dates.add(date.fromisoformat(raw))
            except ValueError:
                continue

    return closed_weekdays, closed_dates


def _is_closed_day(target_day: date, closed_weekdays: set[int], closed_dates: set[date]) -> bool:
    """Indique si une date correspond à un jour de fermeture de l'atelier."""
    return target_day.weekday() in closed_weekdays or target_day in closed_dates


def forecast_product_sales(
    db: Session,
    horizon_days: int = 7,
    product_id: int | None = None,
    persist: bool = True,
    exclude_promo_spikes: bool = True,
) -> list[dict[str, Any]]:
    """Prévoit les ventes par produit avec saisonnalité, jours de fermeture et isolation promo."""
    now = datetime.now(timezone.utc)
    lookback_start = now - timedelta(days=90)
    closed_weekdays, closed_dates = _load_workshop_closures(db)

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

    organic_daily_by_product: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    promo_daily_by_product: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    revenue_by_product: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
    units_by_product: dict[int, int] = defaultdict(int)
    all_dates: list[datetime] = []

    for order in orders:
        dt = _ensure_aware(order.created_at)
        all_dates.append(dt)
        day_key = dt.strftime("%Y-%m-%d")
        is_promo_order = order.promotion_id is not None
        for item in order.items:
            if item.product_id is None:
                continue
            if product_id is not None and item.product_id != product_id:
                continue
            if is_promo_order:
                promo_daily_by_product[item.product_id][day_key] += item.quantity
            else:
                organic_daily_by_product[item.product_id][day_key] += item.quantity
            revenue_by_product[item.product_id] += item.line_total
            units_by_product[item.product_id] += item.quantity

    product_ids = sorted(set(organic_daily_by_product.keys()) | set(promo_daily_by_product.keys()))
    if not product_ids:
        return []

    first_day = min(all_dates).date()
    last_day = max(max(all_dates).date(), now.date())
    total_calendar_days = max(1, (last_day - first_day).days + 1)
    full_date_list = [first_day + timedelta(days=offset) for offset in range(total_calendar_days)]
    open_date_list = [d for d in full_date_list if not _is_closed_day(d, closed_weekdays, closed_dates)]
    closed_days_excluded = len(full_date_list) - len(open_date_list)
    if not open_date_list:
        open_date_list = full_date_list
        closed_days_excluded = 0

    observed_days = len(open_date_list)
    if observed_days >= 30:
        confidence = "high"
    elif observed_days >= 7:
        confidence = "medium"
    else:
        confidence = "low"

    day_keys = [d.strftime("%Y-%m-%d") for d in open_date_list]
    seasonality_applied = observed_days >= 14
    target_start = now.date() + timedelta(days=1)
    target_end = now.date() + timedelta(days=horizon_days)
    results: list[dict[str, Any]] = []

    for pid in product_ids:
        product = db.get(Product, pid)
        if product is None or not product.is_active:
            continue

        organic_map = organic_daily_by_product.get(pid, {})
        promo_map = promo_daily_by_product.get(pid, {})
        organic_nonzero = [float(organic_map.get(dk, 0)) for dk in day_keys if organic_map.get(dk, 0) > 0]
        organic_avg = (sum(organic_nonzero) / len(organic_nonzero)) if organic_nonzero else 0.0

        series: list[float] = []
        promo_adjusted_days = 0
        has_organic_baseline = len(organic_nonzero) >= 3 and organic_avg > 0.0
        for dk in day_keys:
            org_qty = float(organic_map.get(dk, 0))
            prm_qty = float(promo_map.get(dk, 0))
            day_total = org_qty + prm_qty
            if (
                exclude_promo_spikes
                and prm_qty > 0.0
                and has_organic_baseline
                and day_total > organic_avg * 1.5
            ):
                promo_adjusted_days += 1
                series.append(max(org_qty, organic_avg))
            else:
                series.append(day_total)

        daily_base = _linear_trend_daily_prediction(series)
        wd_factors = _compute_weekday_factors(open_date_list, series)

        # Projection jour par jour en excluant les jours de fermeture atelier
        future_total = 0.0
        open_horizon_days = 0
        for step in range(1, horizon_days + 1):
            future_day = now.date() + timedelta(days=step)
            if _is_closed_day(future_day, closed_weekdays, closed_dates):
                continue
            open_horizon_days += 1
            future_total += daily_base * wd_factors[future_day.weekday()]

        predicted_units = Decimal(str(round(future_total, 2))).quantize(Decimal("0.01"))
        avg_unit_price = (
            revenue_by_product[pid] / Decimal(units_by_product[pid])
            if units_by_product[pid] > 0
            else product.base_price
        )
        predicted_revenue = (predicted_units * avg_unit_price).quantize(Decimal("0.01"))
        mae, mape = _compute_backtest_metrics(open_date_list, series)
        baseline_mae = _compute_naive_baseline_mae(series)
        reliability_tier, beats_naive, reliability_warning = _classify_forecast_reliability(
            observed_days=observed_days,
            mae=mae,
            mape=mape,
            baseline_mae=baseline_mae,
        )
        uncertainty_band = (
            float(mae) * max(1, open_horizon_days)
            if mae is not None and mae > Decimal("0")
            else max(1.0, float(predicted_units) * 0.25)
        )
        predicted_min = round(max(0.0, float(predicted_units) - uncertainty_band), 2)
        predicted_max = round(float(predicted_units) + uncertainty_band, 2)

        if persist:
            db.add(
                SalesForecast(
                    product_id=pid,
                    horizon_days=horizon_days,
                    target_start_date=target_start,
                    target_end_date=target_end,
                    predicted_units=predicted_units,
                    predicted_revenue=predicted_revenue,
                    confidence_level=confidence,
                    mae=mae,
                    mape=mape,
                    computed_at=now,
                )
            )

        results.append(
            {
                "product_id": pid,
                "product_name": product.name,
                "horizon_days": horizon_days,
                "open_horizon_days": open_horizon_days,
                "observed_days": observed_days,
                "closed_days_excluded": closed_days_excluded,
                "promo_adjusted_days": promo_adjusted_days,
                "predicted_units": float(predicted_units),
                "predicted_units_min": predicted_min,
                "predicted_units_max": predicted_max,
                "predicted_revenue": float(predicted_revenue),
                "confidence_level": confidence,
                "reliability_tier": reliability_tier,
                "reliability_warning": reliability_warning,
                "seasonality_applied": seasonality_applied,
                "mae": float(mae) if mae is not None else None,
                "mape": float(mape) if mape is not None else None,
                "baseline_mae": float(baseline_mae) if baseline_mae is not None else None,
                "beats_naive_baseline": beats_naive,
            }
        )

    if persist:
        db.commit()

    return sorted(results, key=lambda r: r["predicted_revenue"], reverse=True)


def evaluate_matured_forecasts(
    db: Session,
    as_of_date: date | None = None,
    product_id: int | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Compare les prévisions échues aux ventes réelles constatées et persiste les écarts."""
    now = datetime.now(timezone.utc)
    ref_date = as_of_date or now.date()

    stmt = select(SalesForecast).where(SalesForecast.evaluated_at.is_(None))
    if product_id is not None:
        stmt = stmt.where(SalesForecast.product_id == product_id)
    candidates = list(db.scalars(stmt.order_by(SalesForecast.computed_at.asc(), SalesForecast.id.asc())).all())

    matured: list[tuple[SalesForecast, date, date]] = []
    pending_count = 0
    for row in candidates:
        base_day = _ensure_aware(row.computed_at).date()
        start_d = row.target_start_date or (base_day + timedelta(days=1))
        end_d = row.target_end_date or (base_day + timedelta(days=row.horizon_days))
        if end_d < ref_date:
            matured.append((row, start_d, end_d))
        else:
            pending_count += 1

    if not matured:
        return {
            "evaluated_count": 0,
            "pending_count": pending_count,
            "as_of_date": ref_date.isoformat(),
            "evaluated_forecast_ids": [],
        }

    min_start = min(item[1] for item in matured)
    max_end = max(item[2] for item in matured)
    start_dt = datetime.combine(min_start, datetime.min.time(), tzinfo=timezone.utc)
    end_dt = datetime.combine(max_end + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)

    orders = list(
        db.scalars(
            select(Order).where(
                Order.status.notin_(EXCLUDED_ORDER_STATUSES),
                Order.created_at >= start_dt,
                Order.created_at < end_dt,
            )
        ).all()
    )

    daily_actuals: dict[tuple[int, date], tuple[Decimal, Decimal]] = defaultdict(
        lambda: (Decimal("0.00"), Decimal("0.00"))
    )
    for order in orders:
        order_day = _ensure_aware(order.created_at).date()
        for item in order.items:
            if item.product_id is None:
                continue
            prev_u, prev_r = daily_actuals[(item.product_id, order_day)]
            daily_actuals[(item.product_id, order_day)] = (
                prev_u + Decimal(item.quantity),
                prev_r + item.line_total,
            )

    evaluated_ids: list[int] = []
    for row, start_d, end_d in matured:
        actual_u = Decimal("0.00")
        actual_r = Decimal("0.00")
        cursor = start_d
        while cursor <= end_d:
            day_u, day_r = daily_actuals.get((row.product_id, cursor), (Decimal("0.00"), Decimal("0.00")))
            actual_u += day_u
            actual_r += day_r
            cursor += timedelta(days=1)

        abs_err = abs(actual_u - row.predicted_units).quantize(Decimal("0.01"))
        pct_err = (
            ((abs_err / actual_u) * Decimal("100")).quantize(Decimal("0.01"))
            if actual_u > Decimal("0.00")
            else None
        )
        row.target_start_date = start_d
        row.target_end_date = end_d
        row.actual_units = actual_u.quantize(Decimal("0.01"))
        row.actual_revenue = actual_r.quantize(Decimal("0.01"))
        row.actual_abs_error = abs_err
        row.actual_pct_error = pct_err
        row.evaluated_at = now
        evaluated_ids.append(row.id)

    if persist:
        db.commit()

    return {
        "evaluated_count": len(evaluated_ids),
        "pending_count": pending_count,
        "as_of_date": ref_date.isoformat(),
        "evaluated_forecast_ids": evaluated_ids,
    }


def get_forecast_accuracy_report(
    db: Session,
    product_id: int | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Construit le rapport prévu vs réalisé (MAE, MAPE, biais et historique évalué)."""
    stmt = select(SalesForecast).where(SalesForecast.evaluated_at.is_not(None))
    if product_id is not None:
        stmt = stmt.where(SalesForecast.product_id == product_id)
    rows = list(
        db.scalars(
            stmt.order_by(SalesForecast.evaluated_at.desc(), SalesForecast.id.desc()).limit(limit)
        ).all()
    )

    if not rows:
        return {
            "evaluated_count": 0,
            "overall_mae": None,
            "overall_mape": None,
            "mean_bias": None,
            "bias_direction": "indetermine",
            "by_product": [],
            "recent_evaluations": [],
        }

    abs_errors: list[float] = []
    pct_errors: list[float] = []
    biases: list[float] = []
    grouped: dict[int, list[SalesForecast]] = defaultdict(list)

    for row in rows:
        grouped[row.product_id].append(row)
        if row.actual_abs_error is not None:
            abs_errors.append(float(row.actual_abs_error))
        if row.actual_pct_error is not None:
            pct_errors.append(float(row.actual_pct_error))
        if row.actual_units is not None:
            biases.append(float(row.predicted_units - row.actual_units))

    overall_mae = round(sum(abs_errors) / len(abs_errors), 2) if abs_errors else None
    overall_mape = round(sum(pct_errors) / len(pct_errors), 2) if pct_errors else None
    mean_bias = round(sum(biases) / len(biases), 2) if biases else None
    if mean_bias is None:
        bias_direction = "indetermine"
    elif mean_bias > 0.25:
        bias_direction = "sur_prevision"
    elif mean_bias < -0.25:
        bias_direction = "sous_prevision"
    else:
        bias_direction = "equilibre"

    by_product: list[dict[str, Any]] = []
    for pid, p_rows in sorted(grouped.items()):
        product = db.get(Product, pid)
        p_abs = [float(r.actual_abs_error) for r in p_rows if r.actual_abs_error is not None]
        p_pct = [float(r.actual_pct_error) for r in p_rows if r.actual_pct_error is not None]
        p_bias = [float(r.predicted_units - r.actual_units) for r in p_rows if r.actual_units is not None]
        by_product.append(
            {
                "product_id": pid,
                "product_name": product.name if product is not None else f"Produit #{pid}",
                "evaluated_count": len(p_rows),
                "mae": round(sum(p_abs) / len(p_abs), 2) if p_abs else None,
                "mape": round(sum(p_pct) / len(p_pct), 2) if p_pct else None,
                "mean_bias": round(sum(p_bias) / len(p_bias), 2) if p_bias else None,
            }
        )

    recent_evaluations = [
        {
            "id": row.id,
            "product_id": row.product_id,
            "horizon_days": row.horizon_days,
            "target_start_date": row.target_start_date.isoformat() if row.target_start_date is not None else None,
            "target_end_date": row.target_end_date.isoformat() if row.target_end_date is not None else None,
            "predicted_units": float(row.predicted_units),
            "predicted_revenue": float(row.predicted_revenue),
            "actual_units": float(row.actual_units) if row.actual_units is not None else None,
            "actual_revenue": float(row.actual_revenue) if row.actual_revenue is not None else None,
            "actual_abs_error": float(row.actual_abs_error) if row.actual_abs_error is not None else None,
            "actual_pct_error": float(row.actual_pct_error) if row.actual_pct_error is not None else None,
            "confidence_level": row.confidence_level,
            "mae": float(row.mae) if row.mae is not None else None,
            "mape": float(row.mape) if row.mape is not None else None,
            "evaluated_at": row.evaluated_at.isoformat() if row.evaluated_at is not None else None,
            "computed_at": row.computed_at.isoformat(),
        }
        for row in rows
    ]

    return {
        "evaluated_count": len(rows),
        "overall_mae": overall_mae,
        "overall_mape": overall_mape,
        "mean_bias": mean_bias,
        "bias_direction": bias_direction,
        "by_product": by_product,
        "recent_evaluations": recent_evaluations,
    }


def list_forecast_history(
    db: Session,
    product_id: int | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Retourne l'historique des prévisions persistées pour le suivi prévu vs réalisé."""
    stmt = select(SalesForecast)
    if product_id is not None:
        stmt = stmt.where(SalesForecast.product_id == product_id)
    rows = list(db.scalars(stmt.order_by(SalesForecast.computed_at.desc(), SalesForecast.id.desc()).limit(limit)).all())
    return [
        {
            "id": row.id,
            "product_id": row.product_id,
            "horizon_days": row.horizon_days,
            "target_start_date": row.target_start_date.isoformat() if row.target_start_date is not None else None,
            "target_end_date": row.target_end_date.isoformat() if row.target_end_date is not None else None,
            "predicted_units": float(row.predicted_units),
            "predicted_revenue": float(row.predicted_revenue),
            "actual_units": float(row.actual_units) if row.actual_units is not None else None,
            "actual_revenue": float(row.actual_revenue) if row.actual_revenue is not None else None,
            "actual_abs_error": float(row.actual_abs_error) if row.actual_abs_error is not None else None,
            "actual_pct_error": float(row.actual_pct_error) if row.actual_pct_error is not None else None,
            "confidence_level": row.confidence_level,
            "mae": float(row.mae) if row.mae is not None else None,
            "mape": float(row.mape) if row.mape is not None else None,
            "evaluated_at": row.evaluated_at.isoformat() if row.evaluated_at is not None else None,
            "computed_at": row.computed_at.isoformat(),
        }
        for row in rows
    ]


def _compute_ingredient_waste_rate(db: Session, ingredient_id: int) -> Decimal:
    """Calcule le taux historique de perte d'un ingrédient (plafonné à 50 %)."""
    movements = list(
        db.scalars(
            select(StockMovement).where(
                StockMovement.ingredient_id == ingredient_id,
                StockMovement.movement_type.in_([StockMovementType.OUT, StockMovementType.WASTE]),
            )
        ).all()
    )
    out_qty = sum((m.quantity for m in movements if m.movement_type == StockMovementType.OUT), Decimal("0.000"))
    waste_qty = sum((m.quantity for m in movements if m.movement_type == StockMovementType.WASTE), Decimal("0.000"))
    total_consumed = out_qty + waste_qty
    if total_consumed <= Decimal("0.000") or waste_qty <= Decimal("0.000"):
        return Decimal("0.0000")
    raw_rate = waste_qty / total_consumed
    return min(Decimal("0.5000"), raw_rate).quantize(Decimal("0.0001"))


def forecast_ingredient_needs(
    db: Session,
    horizon_days: int = 7,
    safety_margin_pct: Decimal = Decimal("10.0"),
) -> list[dict[str, Any]]:
    """Estime les besoins futurs en matières premières avec pertes historiques et marge de sécurité."""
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

    tier_rank = {"insuffisant": 0, "faible": 1, "moyenne": 2, "elevee": 3}
    worst_tier = min(
        (str(p.get("reliability_tier", "insuffisant")) for p in sales_preds),
        key=lambda t: tier_rank.get(t, 0),
    )
    ing_warning = (
        "Fiabilité prévisionnelle limitée : vérifiez les quantités avant de lancer les achats."
        if worst_tier in ("insuffisant", "faible")
        else None
    )

    safety_multiplier = Decimal("1.0000") + (safety_margin_pct / Decimal("100"))
    results: list[dict[str, Any]] = []

    for ing_id, predicted_qty in required_by_ing.items():
        ingredient = db.get(Ingredient, ing_id)
        if ingredient is None:
            continue
        waste_rate = _compute_ingredient_waste_rate(db, ingredient.id)
        adjusted_qty = (predicted_qty * (Decimal("1.0000") + waste_rate) * safety_multiplier).quantize(
            Decimal("0.001")
        )
        to_buy = max(Decimal("0.000"), adjusted_qty - ingredient.current_stock).quantize(Decimal("0.001"))
        estimated_cost = (to_buy * ingredient.unit_cost).quantize(Decimal("0.01"))
        results.append(
            {
                "ingredient_id": ingredient.id,
                "ingredient_name": ingredient.name,
                "unit": ingredient.unit,
                "horizon_days": horizon_days,
                "predicted_quantity": float(predicted_qty),
                "waste_rate_pct": float((waste_rate * Decimal("100")).quantize(Decimal("0.01"))),
                "safety_margin_pct": float(safety_margin_pct),
                "adjusted_quantity": float(adjusted_qty),
                "current_stock": float(ingredient.current_stock),
                "recommended_purchase_quantity": float(to_buy),
                "estimated_purchase_cost": float(estimated_cost),
                "reliability_tier": worst_tier,
                "reliability_warning": ing_warning,
            }
        )

    return sorted(results, key=lambda r: (r["recommended_purchase_quantity"], r["adjusted_quantity"]), reverse=True)


def _bestseller_fallback_products(
    db: Session,
    exclude_ids: set[int],
    limit: int,
    preferred_category_id: int | None = None,
) -> list[dict[str, Any]]:
    """Retourne les meilleures ventes actives en repli pour le démarrage à froid."""
    if limit <= 0:
        return []

    orders = list(
        db.scalars(select(Order).where(Order.status.notin_(EXCLUDED_ORDER_STATUSES))).all()
    )
    sales_count: dict[int, int] = defaultdict(int)
    for order in orders:
        for item in order.items:
            if item.product_id is not None:
                sales_count[item.product_id] += item.quantity

    candidates = list(
        db.scalars(
            select(Product).where(
                Product.is_active.is_(True),
                Product.is_available.is_(True),
            )
        ).all()
    )
    candidates = [p for p in candidates if p.id not in exclude_ids]

    def sort_key(prod: Product) -> tuple[int, int, int]:
        same_cat = 1 if (preferred_category_id is not None and prod.category_id == preferred_category_id) else 0
        return (same_cat, sales_count.get(prod.id, 0), prod.id)

    candidates.sort(key=sort_key, reverse=True)
    fallback: list[dict[str, Any]] = []
    for prod in candidates[:limit]:
        source = (
            "category_bestseller"
            if (preferred_category_id is not None and prod.category_id == preferred_category_id)
            else "global_bestseller"
        )
        fallback.append(
            {
                "product_id": prod.id,
                "product_name": prod.name,
                "base_price": float(prod.base_price),
                "image_url": prod.image_url,
                "co_occurrence_count": 0,
                "confidence": 0.0,
                "lift": 0.0,
                "source": source,
            }
        )
    return fallback


def recommend_complementary_products(
    db: Session,
    product_id: int,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Suggère des produits complémentaires par co-occurrence avec repli démarrage à froid."""
    target_product = db.get(Product, product_id)
    if target_product is None or not target_product.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")

    orders = list(
        db.scalars(select(Order).where(Order.status.notin_(EXCLUDED_ORDER_STATUSES))).all()
    )
    total_orders = len(orders)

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

    recommendations: list[dict[str, Any]] = []
    included_ids: set[int] = {product_id}

    if total_orders > 0 and target_orders_count > 0:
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
                    "source": "co_occurrence",
                }
            )
        recommendations.sort(key=lambda r: (r["co_occurrence_count"], r["lift"]), reverse=True)
        recommendations = recommendations[:limit]
        included_ids.update(r["product_id"] for r in recommendations)

    # Repli démarrage à froid si le nombre de suggestions est inférieur à limit
    if len(recommendations) < limit:
        recommendations.extend(
            _bestseller_fallback_products(
                db=db,
                exclude_ids=included_ids,
                limit=limit - len(recommendations),
                preferred_category_id=target_product.category_id,
            )
        )

    return recommendations[:limit]


def recommend_for_customer(
    db: Session,
    customer_id: int,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Recommande des produits personnalisés selon l'historique et les favoris d'un client."""
    customer_orders = list(
        db.scalars(
            select(Order).where(
                Order.customer_id == customer_id,
                Order.status.notin_(EXCLUDED_ORDER_STATUSES),
            )
        ).all()
    )
    purchased_ids = {
        item.product_id
        for order in customer_orders
        for item in order.items
        if item.product_id is not None
    }
    favorite_ids = set(
        db.scalars(
            select(CustomerFavorite.product_id).where(CustomerFavorite.customer_id == customer_id)
        ).all()
    )
    seed_ids = purchased_ids | favorite_ids

    all_orders = list(
        db.scalars(select(Order).where(Order.status.notin_(EXCLUDED_ORDER_STATUSES))).all()
    )
    co_scores: dict[int, int] = defaultdict(int)
    if seed_ids:
        for order in all_orders:
            order_pids = {item.product_id for item in order.items if item.product_id is not None}
            if order_pids & seed_ids:
                for pid in order_pids:
                    if pid not in purchased_ids:
                        co_scores[pid] += 1

    recommendations: list[dict[str, Any]] = []
    included_ids: set[int] = set(purchased_ids)

    for pid, score in sorted(co_scores.items(), key=lambda pair: pair[1], reverse=True):
        product = db.get(Product, pid)
        if product is None or not product.is_active or not product.is_available:
            continue
        recommendations.append(
            {
                "product_id": product.id,
                "product_name": product.name,
                "base_price": float(product.base_price),
                "image_url": product.image_url,
                "score": score,
                "source": "personalized_co_occurrence",
            }
        )
        included_ids.add(product.id)
        if len(recommendations) >= limit:
            break

    if len(recommendations) < limit:
        for fb in _bestseller_fallback_products(
            db=db,
            exclude_ids=included_ids,
            limit=limit - len(recommendations),
        ):
            recommendations.append(
                {
                    "product_id": fb["product_id"],
                    "product_name": fb["product_name"],
                    "base_price": fb["base_price"],
                    "image_url": fb["image_url"],
                    "score": 0,
                    "source": fb["source"],
                }
            )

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


def compute_data_readiness(db: Session) -> dict[str, Any]:
    """Évalue si le volume et l'historique collectés suffisent avant d'entraîner des modèles avancés."""
    valid_orders = list(
        db.scalars(select(Order).where(Order.status.notin_(EXCLUDED_ORDER_STATUSES))).all()
    )
    orders_count = len(valid_orders)
    order_dates = {o.created_at.date() for o in valid_orders if o.created_at is not None}
    history_span_days = (
        (max(order_dates) - min(order_dates)).days + 1 if len(order_dates) >= 2 else len(order_dates)
    )
    customer_order_counts: dict[int, int] = defaultdict(int)
    for order in valid_orders:
        customer_order_counts[order.customer_id] += 1
    repeat_customers = sum(1 for c in customer_order_counts.values() if c >= 2)
    behavior_events_count = int(db.scalar(select(func.count(UserBehaviorEvent.id))) or 0)
    products_count = int(db.scalar(select(func.count(Product.id)).where(Product.is_active.is_(True))) or 0)

    def _model_gate(name: str, checks: list[tuple[str, int, int]]) -> dict[str, Any]:
        ratios = [min(1.0, current / target) if target > 0 else 1.0 for _, current, target in checks]
        progress_pct = round((sum(ratios) / len(ratios)) * 100, 1) if ratios else 100.0
        ready = all(current >= target for _, current, target in checks)
        return {
            "model": name,
            "status": "ready_for_training" if ready else "collecting_data",
            "ready": ready,
            "progress_pct": progress_pct,
            "criteria": [
                {"metric": metric, "current": current, "target": target, "met": current >= target}
                for metric, current, target in checks
            ],
        }

    models = [
        _model_gate(
            "advanced_demand_forecasting",
            [
                ("valid_orders", orders_count, 200),
                ("history_span_days", history_span_days, 90),
                ("active_products", products_count, 5),
            ],
        ),
        _model_gate(
            "churn_prediction_ml",
            [
                ("valid_orders", orders_count, 150),
                ("repeat_customers", repeat_customers, 30),
                ("history_span_days", history_span_days, 60),
            ],
        ),
        _model_gate(
            "hybrid_behavioral_recommendations",
            [
                ("behavior_events", behavior_events_count, 500),
                ("valid_orders", orders_count, 100),
                ("active_products", products_count, 5),
            ],
        ),
    ]

    return {
        "collected_metrics": {
            "valid_orders": orders_count,
            "active_days_with_orders": len(order_dates),
            "history_span_days": history_span_days,
            "repeat_customers": repeat_customers,
            "behavior_events": behavior_events_count,
            "active_products": products_count,
        },
        "overall_status": (
            "ready_for_advanced_ml" if all(m["ready"] for m in models) else "collecting_data"
        ),
        "models": models,
    }
