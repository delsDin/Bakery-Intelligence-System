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

    # 3. Prévisions matières premières :
    # Avec marge de sécurité par défaut de 10% : 35 * 1.1 = 38.5 kg - 2 kg = 36.5 kg * 1000 = 36500
    ing_preds = client.get("/api/analytics/forecasts/ingredients?horizon_days=7", headers=stock_headers).json()
    assert len(ing_preds) == 1
    assert ing_preds[0]["predicted_quantity"] == 35.0
    assert ing_preds[0]["safety_margin_pct"] == 10.0
    assert ing_preds[0]["adjusted_quantity"] == 38.5
    assert ing_preds[0]["recommended_purchase_quantity"] == 36.5
    assert ing_preds[0]["estimated_purchase_cost"] == 36500.0

    # Avec safety_margin_pct=0 : 35 - 2 = 33 kg
    ing_preds_zero = client.get(
        "/api/analytics/forecasts/ingredients?horizon_days=7&safety_margin_pct=0",
        headers=stock_headers,
    ).json()
    assert ing_preds_zero[0]["recommended_purchase_quantity"] == 33.0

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


def test_ml_enhancements_cold_start_personalized_waste_history_and_churn(client):
    """Vérifie démarrage à froid, recommandations client, pertes, historisation et détection de churn."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Viennoiseries", "slug": "viennoiseries"}).json()["id"]
    p_a = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Croissant", "slug": "croissant", "base_price": "1000.00"},
    ).json()["id"]
    p_b = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Pain Chocolat", "slug": "pain-chocolat", "base_price": "1200.00"},
    ).json()["id"]
    p_new = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Brioche Nouvelle", "slug": "brioche-nouvelle", "base_price": "2000.00"},
    ).json()["id"]

    # Ingrédient avec mouvements de sortie (4 kg) et perte (1 kg) => taux de perte = 1 / 5 = 20%
    butter_id = client.post(
        "/api/recipes/ingredients",
        headers=admin_headers,
        json={"name": "Beurre ML", "unit": "kg", "unit_cost": "3000.00", "current_stock": "10.000", "min_stock_alert": "1.000"},
    ).json()["id"]
    client.post(
        "/api/recipes",
        headers=admin_headers,
        json={"product_id": p_a, "items": [{"ingredient_id": butter_id, "quantity": "0.500"}]},
    )
    client.post(
        "/api/inventory/movements",
        headers=admin_headers,
        json={"ingredient_id": butter_id, "movement_type": "sortie", "quantity": "4.000"},
    )
    client.post(
        "/api/inventory/movements",
        headers=admin_headers,
        json={"ingredient_id": butter_id, "movement_type": "perte", "quantity": "1.000"},
    )

    # Nouveau client sans historique : recommandations personnalisées basculent sur les meilleures ventes
    c1_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Lina", "last_name": "Mensah", "phone": "+22997009001", "password": "Password123!"},
    ).json()["access_token"]
    c1_headers = {"Authorization": f"Bearer {c1_token}"}

    cold_cust_recs = client.get("/api/customers/me/recommendations?limit=2", headers=c1_headers)
    assert cold_cust_recs.status_code == 200
    assert len(cold_cust_recs.json()) == 2
    assert cold_cust_recs.json()[0]["source"] == "global_bestseller"

    # Démarrage à froid produit : p_new n'a aucune commande mais reçoit des suggestions de sa catégorie
    cold_prod_recs = client.get(f"/api/products/{p_new}/recommendations?limit=2")
    assert cold_prod_recs.status_code == 200
    assert len(cold_prod_recs.json()) == 2
    assert cold_prod_recs.json()[0]["source"] == "category_bestseller"

    # Commandes combinées (p_a + p_b) pour créer une co-occurrence
    c2_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Paul", "last_name": "Akpo", "phone": "+22997009002", "password": "Password123!"},
    ).json()["access_token"]
    c2_headers = {"Authorization": f"Bearer {c2_token}"}

    client.post(
        "/api/orders/customer",
        headers=c2_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": p_a, "quantity": 2}, {"product_id": p_b, "quantity": 1}]},
    )
    # C1 commande uniquement p_a => recommandation personnalisée priorise p_b
    client.post(
        "/api/orders/customer",
        headers=c1_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": p_a, "quantity": 2}]},
    )
    pers_recs = client.get("/api/customers/me/recommendations?limit=2", headers=c1_headers).json()
    assert pers_recs[0]["product_id"] == p_b
    assert pers_recs[0]["source"] == "personalized_co_occurrence"

    # Taux de perte (20%) appliqué dans la prévision matières premières
    ing_f = client.get("/api/analytics/forecasts/ingredients?horizon_days=7&safety_margin_pct=10", headers=admin_headers).json()
    assert ing_f[0]["waste_rate_pct"] == 20.0
    assert ing_f[0]["adjusted_quantity"] > ing_f[0]["predicted_quantity"]

    # Historisation des prévisions : deux rafraîchissements conservent 2 enregistrements distincts par produit
    assert client.post("/api/analytics/forecasts/sales/refresh?horizon_days=7", headers=admin_headers).status_code == 200
    assert client.post("/api/analytics/forecasts/sales/refresh?horizon_days=7", headers=admin_headers).status_code == 200
    hist = client.get(f"/api/analytics/forecasts/history?product_id={p_a}", headers=admin_headers).json()
    assert len(hist) == 2

    # Rafraîchissement RFM initial et filtre churn_only
    assert client.post("/api/analytics/segments/refresh", headers=admin_headers).status_code == 200
    churn_list = client.get("/api/analytics/segments?churn_only=true", headers=admin_headers).json()
    assert churn_list == []


def test_seasonality_and_backtesting_unit():
    """Vérifie le calcul des coefficients hebdomadaires et des métriques MAE/MAPE sur 21 jours."""
    from datetime import date as dt_date
    from app.modules.analytics_ml.ml_service import _compute_backtest_metrics, _compute_weekday_factors

    start = dt_date(2026, 1, 5)  # Lundi
    dates = [start + timedelta(days=i) for i in range(21)]
    # Pics de week-end (samedi=5, dimanche=6) à 10 unités, semaine à 2 unités
    values = [10.0 if d.weekday() in (5, 6) else 2.0 for d in dates]

    factors = _compute_weekday_factors(dates, values)
    assert factors[5] > factors[0]
    assert factors[6] > factors[1]

    mae, mape = _compute_backtest_metrics(dates, values)
    assert mae is not None and mae >= 0
    assert mape is not None and mape >= 0

