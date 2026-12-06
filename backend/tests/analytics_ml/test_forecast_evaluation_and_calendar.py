"""Tests du suivi prévu vs réalisé et du calendrier de fermeture des prévisions.

Couvre la validation des jours fermés dans ShopSettings, l'exclusion des jours
fermés de l'historique et de l'horizon futur, l'isolation des pics promotionnels
et l'évaluation a posteriori (MAE, MAPE, biais) des prévisions échues.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import Customer, DiscountType, Order, OrderItem, OrderStatus, Promotion, SalesForecast


@contextmanager
def _test_db():
    gen = app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        yield db
    finally:
        try:
            next(gen)
        except StopIteration:
            pass


def _admin_headers(client) -> dict[str, str]:
    resp = client.post(
        "/api/auth/staff/login",
        json={
            "email": settings.DEFAULT_ADMIN_EMAIL,
            "password": settings.DEFAULT_ADMIN_PASSWORD,
        },
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _seed_product(client, admin_headers: dict[str, str], suffix: str) -> int:
    cat = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": f"Cat Forecast {suffix}", "slug": f"cat-forecast-{suffix}"},
    )
    assert cat.status_code == 201
    prod = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat.json()["id"],
            "name": f"Tarte {suffix}",
            "slug": f"tarte-{suffix}",
            "base_price": "1500.00",
            "packaging_cost": "100.00",
            "is_active": True,
        },
    )
    assert prod.status_code == 201
    return prod.json()["id"]


def _seed_customer(db, phone: str) -> int:
    customer = Customer(first_name="Client", last_name="Forecast", phone=phone)
    db.add(customer)
    db.commit()
    db.refresh(customer)
    return customer.id


def _insert_order(
    db,
    *,
    reference: str,
    customer_id: int,
    product_id: int,
    quantity: int,
    created_at: datetime,
    status: OrderStatus = OrderStatus.COMPLETED,
    promotion_id: int | None = None,
) -> None:
    unit_price = Decimal("1500.00")
    line_total = unit_price * Decimal(quantity)
    order = Order(
        reference=reference,
        customer_id=customer_id,
        status=status,
        promotion_id=promotion_id,
        subtotal_amount=line_total,
        total_amount=line_total,
        paid_amount=line_total,
        balance_due=Decimal("0.00"),
        created_at=created_at,
    )
    order.items.append(
        OrderItem(
            product_id=product_id,
            product_name="Tarte",
            quantity=quantity,
            unit_price=unit_price,
            unit_cost_snapshot=Decimal("500.00"),
            line_total=line_total,
        )
    )
    db.add(order)


def test_shop_settings_closed_days_validation_and_forecast_exclusion(client):
    """Vérifie la validation des jours fermés et leur exclusion de l'historique et de l'horizon."""
    admin_headers = _admin_headers(client)
    product_id = _seed_product(client, admin_headers, "closed")
    with _test_db() as db_session:
        customer_id = _seed_customer(db_session, "+2250709001122")

    # Rejet des formats invalides
    assert (
        client.patch(
            "/api/settings",
            headers=admin_headers,
            json={"closed_weekdays": "9"},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            "/api/settings",
            headers=admin_headers,
            json={"closed_dates": "2026-99-99"},
        ).status_code
        == 422
    )

    now = datetime.now(timezone.utc)
    with _test_db() as db_session:
        for offset in range(1, 11):
            _insert_order(
                db_session,
                reference=f"ORD-CL-{offset}",
                customer_id=customer_id,
                product_id=product_id,
                quantity=4,
                created_at=now - timedelta(days=offset),
            )
        db_session.commit()

    # Prévision sans jour de fermeture
    open_resp = client.get(
        f"/api/analytics/forecasts/sales?horizon_days=7&product_id={product_id}",
        headers=admin_headers,
    )
    assert open_resp.status_code == 200
    open_forecast = open_resp.json()[0]
    assert open_forecast["closed_days_excluded"] == 0
    assert open_forecast["open_horizon_days"] == 7

    # Configuration d'un jour hebdomadaire fermé + demain fermé exceptionnellement
    tomorrow_iso = (now.date() + timedelta(days=1)).isoformat()
    set_resp = client.patch(
        "/api/settings",
        headers=admin_headers,
        json={"closed_weekdays": "6", "closed_dates": tomorrow_iso},
    )
    assert set_resp.status_code == 200
    assert set_resp.json()["closed_weekdays"] == "6"
    assert set_resp.json()["closed_dates"] == tomorrow_iso

    closed_resp = client.get(
        f"/api/analytics/forecasts/sales?horizon_days=7&product_id={product_id}",
        headers=admin_headers,
    )
    assert closed_resp.status_code == 200
    closed_forecast = closed_resp.json()[0]
    assert closed_forecast["closed_days_excluded"] >= 1
    assert closed_forecast["open_horizon_days"] <= 6
    assert closed_forecast["predicted_units"] < open_forecast["predicted_units"]


def test_forecast_isolates_promo_spikes_from_organic_demand(client):
    """Vérifie qu'un pic ponctuel sous promotion ne gonfle pas la prévision organique."""
    admin_headers = _admin_headers(client)
    product_id = _seed_product(client, admin_headers, "promo")
    now = datetime.now(timezone.utc)
    with _test_db() as db_session:
        customer_id = _seed_customer(db_session, "+2250709003344")

        promo = Promotion(
            name="Promo Flash",
            code="FLASH50",
            discount_type=DiscountType.PERCENTAGE,
            discount_value=Decimal("20.00"),
            start_date=now - timedelta(days=5),
            end_date=now + timedelta(days=5),
            is_active=True,
        )
        db_session.add(promo)
        db_session.commit()
        db_session.refresh(promo)

        for offset in range(2, 8):
            _insert_order(
                db_session,
                reference=f"ORD-ORG-{offset}",
                customer_id=customer_id,
                product_id=product_id,
                quantity=2,
                created_at=now - timedelta(days=offset),
            )
        # Pic promotionnel massif la veille
        _insert_order(
            db_session,
            reference="ORD-PRM-SPIKE",
            customer_id=customer_id,
            product_id=product_id,
            quantity=60,
            created_at=now - timedelta(days=1),
            promotion_id=promo.id,
        )
        db_session.commit()

    raw_resp = client.get(
        f"/api/analytics/forecasts/sales?horizon_days=7&product_id={product_id}&exclude_promo_spikes=false",
        headers=admin_headers,
    )
    adj_resp = client.get(
        f"/api/analytics/forecasts/sales?horizon_days=7&product_id={product_id}&exclude_promo_spikes=true",
        headers=admin_headers,
    )
    assert raw_resp.status_code == 200
    assert adj_resp.status_code == 200
    raw_item = raw_resp.json()[0]
    adj_item = adj_resp.json()[0]
    assert adj_item["promo_adjusted_days"] >= 1
    assert adj_item["predicted_units"] < raw_item["predicted_units"]


def test_forecast_actuals_evaluation_and_accuracy_report(client):
    """Vérifie l'évaluation prévu vs réalisé des prévisions échues et le rapport MAE/MAPE/biais."""
    admin_headers = _admin_headers(client)
    product_id = _seed_product(client, admin_headers, "eval")
    now = datetime.now(timezone.utc)
    today = now.date()

    with _test_db() as db_session:
        customer_id = _seed_customer(db_session, "+2250709005566")

        # Prévision échue : fenêtre [J-5 .. J-1], prévu 20 unités
        matured = SalesForecast(
            product_id=product_id,
            horizon_days=5,
            target_start_date=today - timedelta(days=5),
            target_end_date=today - timedelta(days=1),
            predicted_units=Decimal("20.00"),
            predicted_revenue=Decimal("30000.00"),
            confidence_level="medium",
            computed_at=now - timedelta(days=6),
        )
        # Prévision future non échue : doit rester en attente
        future = SalesForecast(
            product_id=product_id,
            horizon_days=7,
            target_start_date=today + timedelta(days=1),
            target_end_date=today + timedelta(days=7),
            predicted_units=Decimal("25.00"),
            predicted_revenue=Decimal("37500.00"),
            confidence_level="medium",
            computed_at=now,
        )
        db_session.add_all([matured, future])

        # Ventes réelles sur [J-5 .. J-1] : 16 unités valides + 10 annulées ignorées
        _insert_order(
            db_session,
            reference="ORD-ACT-1",
            customer_id=customer_id,
            product_id=product_id,
            quantity=10,
            created_at=now - timedelta(days=4),
            status=OrderStatus.COMPLETED,
        )
        _insert_order(
            db_session,
            reference="ORD-ACT-2",
            customer_id=customer_id,
            product_id=product_id,
            quantity=6,
            created_at=now - timedelta(days=2),
            status=OrderStatus.DELIVERED_OR_PICKED_UP,
        )
        _insert_order(
            db_session,
            reference="ORD-ACT-CANCEL",
            customer_id=customer_id,
            product_id=product_id,
            quantity=10,
            created_at=now - timedelta(days=3),
            status=OrderStatus.CANCELLED,
        )
        db_session.commit()

    eval_resp = client.post(
        f"/api/analytics/forecasts/evaluate?product_id={product_id}",
        headers=admin_headers,
    )
    assert eval_resp.status_code == 200, eval_resp.text
    eval_data = eval_resp.json()
    assert eval_data["evaluated_count"] == 1
    assert eval_data["pending_count"] == 1

    # Deuxième passe idempotente
    eval_again = client.post(
        f"/api/analytics/forecasts/evaluate?product_id={product_id}",
        headers=admin_headers,
    )
    assert eval_again.status_code == 200
    assert eval_again.json()["evaluated_count"] == 0

    # Rapport prévu vs réalisé : prévu 20, réalisé 16 -> MAE=4.0, MAPE=25.0%, biais=+4.0 (sur_prevision)
    acc_resp = client.get(
        f"/api/analytics/forecasts/accuracy?product_id={product_id}",
        headers=admin_headers,
    )
    assert acc_resp.status_code == 200, acc_resp.text
    acc = acc_resp.json()
    assert acc["evaluated_count"] == 1
    assert acc["overall_mae"] == 4.0
    assert acc["overall_mape"] == 25.0
    assert acc["mean_bias"] == 4.0
    assert acc["bias_direction"] == "sur_prevision"
    assert len(acc["by_product"]) == 1
    assert acc["recent_evaluations"][0]["actual_units"] == 16.0
    assert acc["recent_evaluations"][0]["actual_abs_error"] == 4.0
    assert acc["recent_evaluations"][0]["evaluated_at"] is not None

    # L'historique reflète aussi les valeurs réelles évaluées
    hist_resp = client.get(
        f"/api/analytics/forecasts/history?product_id={product_id}",
        headers=admin_headers,
    )
    assert hist_resp.status_code == 200
    evaluated_rows = [row for row in hist_resp.json() if row["evaluated_at"] is not None]
    assert len(evaluated_rows) == 1
    assert evaluated_rows[0]["actual_units"] == 16.0
