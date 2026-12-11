from datetime import datetime, timedelta, timezone
import pytest
from pydantic import ValidationError

from app.core.config import DEFAULT_SECRET_KEY, Settings, settings


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _login_admin(client) -> dict[str, str]:
    resp = client.post(
        "/api/auth/staff/login",
        json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": settings.DEFAULT_ADMIN_PASSWORD},
    )
    assert resp.status_code == 200
    return _auth_header(resp.json()["access_token"])


def test_production_rejects_default_secret_key():
    with pytest.raises(ValidationError):
        Settings(ENVIRONMENT="production", SECRET_KEY=DEFAULT_SECRET_KEY)


def test_login_rate_limit(client):
    for _ in range(settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS):
        resp = client.post(
            "/api/auth/staff/login",
            json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": "WrongPassword!"},
        )
        assert resp.status_code == 401

    blocked = client.post(
        "/api/auth/staff/login",
        json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": settings.DEFAULT_ADMIN_PASSWORD},
    )
    assert blocked.status_code == 429


def test_targeted_promotions_state_machine_payments_and_analytics(client):
    admin_headers = _login_admin(client)

    # Catégorie + 2 produits
    cat_id = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": "Pâtisseries", "slug": "patisseries"},
    ).json()["id"]

    p1 = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Cake Vanille", "slug": "cake-vanille", "base_price": "10000.00"},
    ).json()["id"]
    p2 = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Cupcake Choco", "slug": "cupcake-choco", "base_price": "2000.00"},
    ).json()["id"]

    # Ingrédient + Recette sur p1 + lecture recette détaillée
    ing = client.post(
        "/api/recipes/ingredients",
        headers=admin_headers,
        json={
            "name": "Beurre",
            "unit": "kg",
            "unit_cost": "4000.00",
            "current_stock": "0.500",
            "min_stock_alert": "0.200",
        },
    ).json()["id"]
    client.post(
        "/api/recipes",
        headers=admin_headers,
        json={"product_id": p1, "instructions": "Mélanger et cuire 40 min", "items": [{"ingredient_id": ing, "quantity": "0.500"}]},
    )
    recipe_detail = client.get(f"/api/recipes/product/{p1}", headers=admin_headers)
    assert recipe_detail.status_code == 200
    assert recipe_detail.json()["instructions"] == "Mélanger et cuire 40 min"
    assert len(recipe_detail.json()["items"]) == 1

    # Promo > 100% refusée (422)
    now = datetime.now(timezone.utc)
    bad_promo = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Trop élevée",
            "code": "BAD150",
            "discount_type": "percentage",
            "discount_value": "150.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=2)).isoformat(),
        },
    )
    assert bad_promo.status_code == 422

    # Promo ciblée uniquement sur p1 (-20%)
    promo = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Promo Cake uniquement",
            "code": "CAKE20",
            "discount_type": "percentage",
            "discount_value": "20.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=2)).isoformat(),
            "product_ids": [p1],
        },
    )
    assert promo.status_code == 201
    promo_id = promo.json()["id"]

    # Client : inscription, mise à jour profil, adresses
    reg = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Amina", "last_name": "Diallo", "phone": "+22997000099", "password": "Secret123!"},
    )
    cust_headers = _auth_header(reg.json()["access_token"])

    upd_me = client.patch("/api/customers/me", headers=cust_headers, json={"preferences": "Sans arachides"})
    assert upd_me.status_code == 200
    assert upd_me.json()["preferences"] == "Sans arachides"

    addr = client.post(
        "/api/customers/me/addresses",
        headers=cust_headers,
        json={"label": "Bureau", "street": "Av. Steinmetz", "city": "Cotonou"},
    )
    assert addr.status_code == 201
    assert len(client.get("/api/customers/me/addresses", headers=cust_headers).json()) == 1
    assert client.delete(f"/api/customers/me/addresses/{addr.json()['id']}", headers=cust_headers).status_code == 204

    # Promo CAKE20 refusée sur une commande contenant uniquement p2
    ineligible = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={"reception_mode": "retrait", "promotion_code": "CAKE20", "items": [{"product_id": p2, "quantity": 1}]},
    )
    assert ineligible.status_code == 400

    # Commande avec 2x p1 (20000) + 1x p2 (2000) => CAKE20 s'applique UNIQUEMENT aux 20000 de p1 => remise = 4000
    order_resp = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "retrait",
            "promotion_code": "CAKE20",
            "items": [{"product_id": p1, "quantity": 2}, {"product_id": p2, "quantity": 1}],
        },
    )
    assert order_resp.status_code == 201
    order = order_resp.json()
    assert order["subtotal_amount"] == "22000.00"
    assert order["discount_amount"] == "4000.00"
    assert order["total_amount"] == "18000.00"

    # Détail commande côté client
    assert client.get(f"/api/orders/customer/mine/{order['id']}", headers=cust_headers).status_code == 200

    # Machine à états : nouvelle -> terminee interdit (400), nouvelle -> confirmee autorisé
    assert (
        client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": "terminee"}).status_code
        == 400
    )
    assert (
        client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": "confirmee"}).status_code
        == 200
    )

    # Besoins production : 2x p1 => 1.0 kg de beurre requis, 0.5 kg en stock => rupture de 0.5 kg
    needs = client.get("/api/recipes/production-needs", headers=admin_headers).json()
    assert len(needs) == 1
    assert needs[0]["required_quantity"] == 1.0
    assert needs[0]["shortage_quantity"] == 0.5
    assert needs[0]["is_shortage"] is True

    # Paiement en attente puis confirmé via PATCH, et refus de surpaiement
    p_pending = client.post(
        "/api/payments",
        headers=admin_headers,
        json={"order_id": order["id"], "amount": "10000.00", "method": "mobile_money", "status": "en_attente"},
    )
    assert p_pending.status_code == 201
    assert client.get(f"/api/orders/{order['id']}", headers=admin_headers).json()["paid_amount"] == "0.00"

    p_confirmed = client.patch(
        f"/api/payments/{p_pending.json()['id']}",
        headers=admin_headers,
        json={"status": "confirme", "external_reference": "MOMO-OK"},
    )
    assert p_confirmed.status_code == 200
    assert client.get(f"/api/orders/{order['id']}", headers=admin_headers).json()["balance_due"] == "8000.00"

    # Surpaiement refusé (9000 > 8000)
    overpay = client.post(
        "/api/payments",
        headers=admin_headers,
        json={"order_id": order["id"], "amount": "9000.00", "method": "especes"},
    )
    assert overpay.status_code == 400

    # Mes paiements côté client
    assert len(client.get("/api/payments/customer/mine", headers=cust_headers).json()) == 1

    # Fiche client enrichie côté staff
    cust_detail = client.get(f"/api/customers/{order['customer_id']}", headers=admin_headers).json()
    assert cust_detail["orders_count"] == 1
    assert cust_detail["total_spent"] == "18000.00"

    # Stats promotion & Dashboard filtré & Audit logs
    promo_stats = client.get(f"/api/promotions/{promo_id}/stats", headers=admin_headers).json()
    assert promo_stats["orders_count"] == 1
    assert promo_stats["total_discount_given"] == "4000.00"

    dash = client.get("/api/analytics/dashboard?channel=web", headers=admin_headers).json()
    assert dash["filtered_revenue"] == 18000.0
    assert len(dash["most_profitable_products"]) >= 1
    assert len(dash["sales_evolution"]) == 1

    audit_logs = client.get("/api/audit-logs", headers=admin_headers).json()
    assert len(audit_logs) >= 3

