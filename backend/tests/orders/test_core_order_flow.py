from datetime import datetime, timedelta, timezone

from app.core.config import settings


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_full_core_order_business_flow(client):
    # 1. Connexion administrateur
    login_resp = client.post(
        "/api/auth/staff/login",
        json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": settings.DEFAULT_ADMIN_PASSWORD},
    )
    assert login_resp.status_code == 200
    admin_token = login_resp.json()["access_token"]
    admin_headers = _auth_header(admin_token)

    # 2. Création d'un vendeur (RBAC)
    seller_resp = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Awa Vendeuse",
            "email": "awa@bakery.com",
            "password": "Password123!",
            "role_codes": ["commercial"],
        },
    )
    assert seller_resp.status_code == 201
    seller_login = client.post(
        "/api/auth/staff/login",
        json={"email": "awa@bakery.com", "password": "Password123!"},
    )
    seller_headers = _auth_header(seller_login.json()["access_token"])

    # Un vendeur ne peut pas créer un utilisateur (403)
    forbidden = client.get("/api/users", headers=seller_headers)
    assert forbidden.status_code == 403

    # 3. Catalogue : catégorie + produit + option de personnalisation
    cat_resp = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": "Gâteaux d'anniversaire", "slug": "gateaux-anniversaire"},
    )
    assert cat_resp.status_code == 201
    category_id = cat_resp.json()["id"]

    prod_resp = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": category_id,
            "name": "Fraisier Royal",
            "slug": "fraisier-royal",
            "base_price": "15000.00",
            "packaging_cost": "1000.00",
            "options": [
                {"option_type": "taille", "name": "10 parts", "price_delta": "5000.00"},
            ],
        },
    )
    assert prod_resp.status_code == 201
    product = prod_resp.json()
    product_id = product["id"]
    option_id = product["options"][0]["id"]

    # Catalogue public accessible sans auth
    pub_resp = client.get("/api/products")
    assert pub_resp.status_code == 200
    assert len(pub_resp.json()) == 1

    # 4. Ingrédient + Recette + Coût de fabrication + Mouvement de stock
    ing_resp = client.post(
        "/api/recipes/ingredients",
        headers=admin_headers,
        json={
            "name": "Farine T45",
            "unit": "kg",
            "unit_cost": "1200.00",
            "current_stock": "5.000",
            "min_stock_alert": "2.000",
        },
    )
    assert ing_resp.status_code == 201
    ing_id = ing_resp.json()["id"]

    recipe_resp = client.post(
        "/api/recipes",
        headers=admin_headers,
        json={
            "product_id": product_id,
            "yield_quantity": 1,
            "items": [{"ingredient_id": ing_id, "quantity": "2.000"}],
        },
    )
    assert recipe_resp.status_code == 201
    # 2 kg * 1200 + 1000 emballage = 3400 FCFA
    assert recipe_resp.json()["total_production_cost"] == "3400.00"
    assert recipe_resp.json()["estimated_gross_margin"] == "11600.00"

    # Sortie de stock qui déclenche une alerte (5 - 3.5 = 1.5 <= 2.0)
    mv_resp = client.post(
        "/api/inventory/movements",
        headers=admin_headers,
        json={"ingredient_id": ing_id, "movement_type": "sortie", "quantity": "3.500", "reason": "Production"},
    )
    assert mv_resp.status_code == 201
    alerts_resp = client.get("/api/inventory/alerts", headers=admin_headers)
    assert len(alerts_resp.json()) == 1

    # 5. Promotions : une active et une expirée
    now = datetime.now(timezone.utc)
    active_promo = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Promo -10%",
            "code": "BIENVENUE10",
            "discount_type": "percentage",
            "discount_value": "10.00",
            "start_date": (now - timedelta(days=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    )
    assert active_promo.status_code == 201

    expired_promo = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Promo expirée",
            "code": "OLD50",
            "discount_type": "percentage",
            "discount_value": "50.00",
            "start_date": (now - timedelta(days=10)).isoformat(),
            "end_date": (now - timedelta(days=2)).isoformat(),
        },
    )
    assert expired_promo.status_code == 201

    # 6. Inscription client & commande web personnalisée avec livraison + promo active
    reg_resp = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Kofi",
            "last_name": "Mensah",
            "phone": "+22997000001",
            "password": "ClientPassword1!",
        },
    )
    assert reg_resp.status_code == 201
    customer_headers = _auth_header(reg_resp.json()["access_token"])

    # Promo expirée refusée
    bad_order = client.post(
        "/api/orders/customer",
        headers=customer_headers,
        json={
            "reception_mode": "retrait",
            "promotion_code": "OLD50",
            "items": [{"product_id": product_id, "quantity": 1}],
        },
    )
    assert bad_order.status_code == 400

    # Commande valide avec option (+5000) -> 20000 - 10% (2000) + 1500 livraison = 19500
    order_resp = client.post(
        "/api/orders/customer",
        headers=customer_headers,
        json={
            "reception_mode": "livraison",
            "promotion_code": "BIENVENUE10",
            "items": [
                {
                    "product_id": product_id,
                    "quantity": 1,
                    "option_ids": [option_id],
                    "custom_message": "Joyeux anniversaire !",
                }
            ],
            "delivery": {
                "recipient_name": "Kofi Mensah",
                "recipient_phone": "+22997000001",
                "address": "Quartier Haie Vive, Rue 12",
                "zone": "Zone A",
                "fee": "1500.00",
            },
        },
    )
    assert order_resp.status_code == 201
    order = order_resp.json()
    assert order["subtotal_amount"] == "20000.00"
    assert order["discount_amount"] == "2000.00"
    assert order["delivery_fee"] == "1500.00"
    assert order["total_amount"] == "19500.00"
    assert order["balance_due"] == "19500.00"

    # 7. Enregistrement d'un acompte Mobile Money par le vendeur
    pay_resp = client.post(
        "/api/payments",
        headers=seller_headers,
        json={
            "order_id": order["id"],
            "amount": "10000.00",
            "method": "mobile_money",
            "external_reference": "MOMO-123456",
        },
    )
    assert pay_resp.status_code == 201

    updated_order = client.get(f"/api/orders/{order['id']}", headers=seller_headers).json()
    assert updated_order["paid_amount"] == "10000.00"
    assert updated_order["balance_due"] == "9500.00"

    # 8. Saisie d'une commande WhatsApp par le vendeur
    wa_order = client.post(
        "/api/orders",
        headers=seller_headers,
        json={
            "customer_id": order["customer_id"],
            "channel": "whatsapp",
            "reception_mode": "retrait",
            "items": [{"product_id": product_id, "quantity": 1}],
        },
    )
    assert wa_order.status_code == 201
    assert wa_order.json()["channel"] == "whatsapp"

    # 9. Tableau de bord analytique
    dash = client.get("/api/analytics/dashboard", headers=admin_headers)
    assert dash.status_code == 200
    kpis = dash.json()
    assert kpis["total_orders"] == 2
    assert kpis["revenue_today"] == 34500.0  # 19500 + 15000
    assert kpis["payments_received"] == 10000.0
    assert kpis["customer_balance_due"] == 24500.0  # 9500 + 15000
    assert kpis["low_stock_alerts_count"] == 1
