"""Tests automatisés des modules Data Science et Machine Learning.

Couvre les comportements sur base vide, la segmentation RFM et son filtrage,
la prévision des ventes et des matières premières, les recommandations produits
par analyse de panier, l'évaluation comparative des promotions, la validation
des bornes de paramètres et la matrice complète des permissions RBAC.
"""

from datetime import datetime, timedelta, timezone

from app.core.config import settings


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    """Authentifie un membre du personnel et retourne les en-têtes Bearer."""
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_ml_endpoints_on_empty_database(client):
    """Vérifie que tous les endpoints analytiques répondent proprement sans historique."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    assert client.get("/api/analytics/segments", headers=admin_headers).json() == []
    assert client.get("/api/analytics/forecasts/sales", headers=admin_headers).json() == []
    assert client.get("/api/analytics/forecasts/ingredients", headers=admin_headers).json() == []

    promos = client.get("/api/analytics/promotions", headers=admin_headers).json()
    assert promos["baseline_non_promo_orders"] == 0
    assert promos["baseline_avg_order_value"] == 0.0
    assert promos["campaigns"] == []

    # Produit inexistant sur recommandations -> 404
    assert client.get("/api/products/9999/recommendations").status_code == 404

    # Horizon invalide rejeté (422)
    assert client.get("/api/analytics/forecasts/sales?horizon_days=0", headers=admin_headers).status_code == 422
    assert client.get("/api/analytics/forecasts/sales?horizon_days=120", headers=admin_headers).status_code == 422


def test_rfm_forecasts_recommendations_promotions_and_rbac(client):
    """Valide l'ensemble des calculs analytiques et les permissions par rôle."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Création de rôles distincts pour tester la matrice RBAC
    for name, email, role in [
        ("Comm ML", "comm_ml@bakery.com", "commercial"),
        ("Prod ML", "prod_ml@bakery.com", "production"),
        ("Stock ML", "stock_ml@bakery.com", "stocks_finances"),
    ]:
        client.post(
            "/api/users",
            headers=admin_headers,
            json={"full_name": name, "email": email, "password": "Password123!", "role_codes": [role]},
        )
    comm_headers = _login_staff(client, "comm_ml@bakery.com", "Password123!")
    prod_headers = _login_staff(client, "prod_ml@bakery.com", "Password123!")
    stock_headers = _login_staff(client, "stock_ml@bakery.com", "Password123!")

    # Catalogue : gâteau, cupcakes (disponible) et coffret (indisponible)
    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Gateaux", "slug": "gateaux"}).json()["id"]
    cake_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Gateau Anniversaire", "slug": "gateau-anniv", "base_price": "20000.00"},
    ).json()["id"]
    cupcake_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Boite Cupcakes", "slug": "boite-cupcakes", "base_price": "5000.00"},
    ).json()["id"]
    unavailable_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Coffret Ephemere", "slug": "coffret-ephemere", "base_price": "8000.00"},
    ).json()["id"]

    # Ingrédient et recette sur le gâteau (1 kg de farine par gâteau, stock actuel = 2 kg)
    flour_id = client.post(
        "/api/recipes/ingredients",
        headers=admin_headers,
        json={"name": "Farine ML", "unit": "kg", "unit_cost": "1000.00", "current_stock": "2.000", "min_stock_alert": "1.000"},
    ).json()["id"]
    client.post(
        "/api/recipes",
        headers=admin_headers,
        json={"product_id": cake_id, "items": [{"ingredient_id": flour_id, "quantity": "1.000"}]},
    )

    # Promotion active (-10%)
    now = datetime.now(timezone.utc)
    client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Offre Fete",
            "code": "FETE10",
            "discount_type": "percentage",
            "discount_value": "10.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    )

    # Deux clients : C1 (5 commandes récentes dont co-achats) et C2 (1 commande récente)
    c1_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Fatou", "last_name": "Sall", "phone": "+22997001001", "password": "Password123!"},
    ).json()["access_token"]
    c1_headers = {"Authorization": f"Bearer {c1_token}"}

    c2_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Marc", "last_name": "Zinsou", "phone": "+22997001002", "password": "Password123!"},
    ).json()["access_token"]
    c2_headers = {"Authorization": f"Bearer {c2_token}"}

    # C1 passe 5 commandes (4 sans promo : cake + cupcakes, 1 avec promo FETE10 : cake + coffret)
    for _ in range(4):
        resp = client.post(
            "/api/orders/customer",
            headers=c1_headers,
            json={
                "reception_mode": "retrait",
                "items": [{"product_id": cake_id, "quantity": 1}, {"product_id": cupcake_id, "quantity": 1}],
            },
        )
        assert resp.status_code == 201

    promo_order = client.post(
        "/api/orders/customer",
        headers=c1_headers,
        json={
            "reception_mode": "retrait",
            "promotion_code": "FETE10",
            "items": [{"product_id": cake_id, "quantity": 1}, {"product_id": unavailable_id, "quantity": 1}],
        },
    )
    assert promo_order.status_code == 201

    # On rend ensuite le coffret indisponible pour vérifier qu'il n'est plus recommandé
    client.patch(f"/api/products/{unavailable_id}", headers=admin_headers, json={"is_available": False})

    # C2 passe 1 commande valide et 1 commande annulée (qui doit être ignorée)
    client.post(
        "/api/orders/customer",
        headers=c2_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": cupcake_id, "quantity": 1}]},
    )
    cancelled_id = client.post(
        "/api/orders/customer",
        headers=c2_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": cake_id, "quantity": 1}]},
    ).json()["id"]
    client.patch(f"/api/orders/{cancelled_id}/status", headers=admin_headers, json={"status": "annulee"})

    # 1. Segmentation RFM : C1 = Champions (5 commandes, montant max), C2 = A potentiel (1 commande récente)
    segments = client.get("/api/analytics/segments", headers=admin_headers).json()
    assert len(segments) == 2
    assert segments[0]["segment_label"] == "Champions"
    assert segments[0]["frequency_count"] == 5
    assert segments[1]["segment_label"] == "A potentiel"
    assert segments[1]["frequency_count"] == 1

    champions_only = client.get("/api/analytics/segments?segment=Champions", headers=comm_headers).json()
    assert len(champions_only) == 1

    # 2. Prévisions des ventes sur 7 jours
    forecasts = client.get(f"/api/analytics/forecasts/sales?horizon_days=7&product_id={cake_id}", headers=prod_headers).json()
    assert len(forecasts) == 1
    assert forecasts[0]["product_id"] == cake_id
    assert forecasts[0]["predicted_units"] == 35.0  # 5 unités sur 1 jour observé * 7 jours
    assert forecasts[0]["confidence_level"] == "low"

    # 3. Prévisions matières premières (35 kg requis - 2 kg en stock = 33 kg à acheter * 1000 = 33000)
    ing_preds = client.get("/api/analytics/forecasts/ingredients?horizon_days=7", headers=stock_headers).json()
    assert len(ing_preds) == 1
    assert ing_preds[0]["predicted_quantity"] == 35.0
    assert ing_preds[0]["recommended_purchase_quantity"] == 33.0
    assert ing_preds[0]["estimated_purchase_cost"] == 33000.0

    # 4. Recommandations produits (accès public) : Cupcakes recommandé, Coffret indisponible exclu
    recs = client.get(f"/api/products/{cake_id}/recommendations")
    assert recs.status_code == 200
    rec_list = recs.json()
    assert len(rec_list) == 1
    assert rec_list[0]["product_id"] == cupcake_id
    assert rec_list[0]["co_occurrence_count"] == 4
    assert rec_list[0]["confidence"] == 0.8

    # 5. Évaluation comparative des promotions
    promo_eval = client.get("/api/analytics/promotions", headers=admin_headers).json()
    assert promo_eval["baseline_non_promo_orders"] == 5
    assert len(promo_eval["campaigns"]) == 1
    camp = promo_eval["campaigns"][0]
    assert camp["code"] == "FETE10"
    assert camp["orders_count"] == 1
    assert camp["total_discount_given"] == 2800.0
    assert camp["aov_uplift_pct"] > 0

    # 6. Matrice RBAC stricte
    for path in (
        "/api/analytics/segments",
        "/api/analytics/forecasts/sales",
        "/api/analytics/forecasts/ingredients",
        "/api/analytics/promotions",
    ):
        assert client.get(path, headers=c1_headers).status_code == 403

    assert client.get("/api/analytics/segments", headers=prod_headers).status_code == 403
    assert client.get("/api/analytics/promotions", headers=prod_headers).status_code == 403
    assert client.get("/api/analytics/forecasts/ingredients", headers=comm_headers).status_code == 403

