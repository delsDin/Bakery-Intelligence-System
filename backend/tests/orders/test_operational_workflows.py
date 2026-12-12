"""Tests automatisés des flux opérationnels de gestion de l'atelier.

Couvre le déstockage automatique lors de la mise en production, la gestion des
fournisseurs et achats avec calcul du CUMP, la tarification par zones de
livraison et affectation de livreurs, les favoris, la modération des avis,
le programme de fidélité et les paramètres globaux de l'atelier.
"""

from datetime import date

from app.core.config import settings


def _login_admin(client) -> dict[str, str]:
    """Authentifie l'administrateur et retourne les en-têtes Bearer."""
    resp = client.post(
        "/api/auth/staff/login",
        json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": settings.DEFAULT_ADMIN_PASSWORD},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_full_operational_workflow(client):
    """Valide les flux opérationnels complets de bout en bout."""
    admin_headers = _login_admin(client)

    # Paramètres de l'atelier : lecture publique puis mise à jour administrateur
    pub_cfg = client.get("/api/settings/public")
    assert pub_cfg.status_code == 200
    assert pub_cfg.json()["loyalty_orders_threshold"] == 5

    upd_cfg = client.patch(
        "/api/settings",
        headers=admin_headers,
        json={
            "shop_name": "Maison Gourmande Cotonou",
            "loyalty_orders_threshold": 1,
            "loyalty_reward_description": "Un gâteau miniature offert",
        },
    )
    assert upd_cfg.status_code == 200
    assert upd_cfg.json()["shop_name"] == "Maison Gourmande Cotonou"

    # Fournisseur, ingrédient et achat avec calcul du CUMP et dépense automatique
    sup = client.post(
        "/api/suppliers",
        headers=admin_headers,
        json={"name": "Grands Moulins du Bénin", "phone": "+22921000001"},
    )
    assert sup.status_code == 201
    supplier_id = sup.json()["id"]

    ing = client.post(
        "/api/recipes/ingredients",
        headers=admin_headers,
        json={
            "name": "Chocolat Noir",
            "unit": "kg",
            "unit_cost": "4000.0000",
            "current_stock": "2.000",
            "min_stock_alert": "1.000",
        },
    ).json()
    ing_id = ing["id"]

    # Achat de 2 kg à 6000 : nouveau stock = 4 kg, CUMP = (2*4000 + 2*6000) / 4 = 5000
    purchase = client.post(
        "/api/purchases",
        headers=admin_headers,
        json={
            "supplier_id": supplier_id,
            "purchase_date": date.today().isoformat(),
            "items": [{"ingredient_id": ing_id, "quantity": "2.000", "unit_cost": "6000.0000"}],
        },
    )
    assert purchase.status_code == 201
    assert purchase.json()["total_amount"] == "12000.00"
    assert purchase.json()["expense_id"] is not None

    ings_after = client.get("/api/recipes/ingredients", headers=admin_headers).json()
    choco = next(i for i in ings_after if i["id"] == ing_id)
    assert choco["current_stock"] == "4.000"
    assert choco["unit_cost"] == "5000.0000"

    expenses = client.get("/api/expenses?category=matieres_premieres", headers=admin_headers).json()
    assert len(expenses) == 1
    assert expenses[0]["amount"] == "12000.00"

    # Produit et recette (1.5 kg de chocolat par unité)
    cat_id = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": "Entremets", "slug": "entremets"},
    ).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Royal Chocolat", "slug": "royal-chocolat", "base_price": "18000.00"},
    ).json()["id"]
    client.post(
        "/api/recipes",
        headers=admin_headers,
        json={"product_id": prod_id, "items": [{"ingredient_id": ing_id, "quantity": "1.500"}]},
    )

    # Zone de livraison et livreur
    zone = client.post(
        "/api/deliveries/zones",
        headers=admin_headers,
        json={"name": "Akpakpa", "fee": "2000.00", "estimated_minutes": 40},
    )
    assert zone.status_code == 201
    zone_id = zone.json()["id"]

    courier = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"full_name": "Kossi Livreur", "phone": "+22997111222", "vehicle_type": "Moto"},
    )
    assert courier.status_code == 201
    courier_id = courier.json()["id"]

    # Compte client, favoris et avis modérés
    reg = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Yasmine", "last_name": "Boko", "phone": "+22997222333", "password": "Password123!"},
    )
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    assert client.post(f"/api/engagement/favorites/{prod_id}", headers=cust_headers).status_code == 201
    assert len(client.get("/api/engagement/favorites", headers=cust_headers).json()) == 1
    assert client.delete(f"/api/engagement/favorites/{prod_id}", headers=cust_headers).status_code == 204
    assert client.get("/api/engagement/favorites", headers=cust_headers).json() == []

    rev = client.post(
        "/api/engagement/reviews",
        headers=cust_headers,
        json={"product_id": prod_id, "rating": 5, "comment": "Délicieux gâteau au chocolat"},
    )
    assert rev.status_code == 201
    assert client.get(f"/api/engagement/products/{prod_id}/reviews").json() == []

    mod = client.patch(
        f"/api/engagement/reviews/{rev.json()['id']}/moderate",
        headers=admin_headers,
        json={"is_approved": True},
    )
    assert mod.status_code == 200
    assert len(client.get(f"/api/engagement/products/{prod_id}/reviews").json()) == 1

    # Commande web avec tarification automatique par zone
    order_resp = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Yasmine Boko",
                "recipient_phone": "+22997222333",
                "address": "Rue 45 Akpakpa",
                "zone_id": zone_id,
            },
        },
    )
    assert order_resp.status_code == 201
    order = order_resp.json()
    assert order["delivery_fee"] == "2000.00"
    assert order["total_amount"] == "20000.00"
    assert order["delivery"]["zone"] == "Akpakpa"

    # Affectation du livreur
    deliv_upd = client.patch(
        f"/api/deliveries/{order['delivery']['id']}",
        headers=admin_headers,
        json={"courier_id": courier_id},
    )
    assert deliv_upd.status_code == 200
    assert deliv_upd.json()["courier_name"] == "Kossi Livreur"
    assert deliv_upd.json()["status"] == "assignee"

    # Mise en production avec déstockage automatique (4.000 - 1.500 = 2.500 kg)
    client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": "confirmee"})
    prep = client.patch(
        f"/api/orders/{order['id']}/status",
        headers=admin_headers,
        json={"status": "en_preparation", "auto_deduct_stock": True},
    )
    assert prep.status_code == 200

    ings_after_prod = client.get("/api/recipes/ingredients", headers=admin_headers).json()
    choco_after = next(i for i in ings_after_prod if i["id"] == ing_id)
    assert choco_after["current_stock"] == "2.500"

    # Règlement du solde, passage en livraison et finalisation pour débloquer la fidélité
    pay = client.post(
        "/api/payments",
        headers=admin_headers,
        json={"order_id": order["id"], "amount": "20000.00", "method": "especes"},
    )
    assert pay.status_code == 201
    assert client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": "prete"}).status_code == 200
    assert (
        client.patch(
            f"/api/orders/{order['id']}/status",
            headers=admin_headers,
            json={"status": "en_livraison_ou_retrait"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/orders/{order['id']}/status",
            headers=admin_headers,
            json={"status": "livree_ou_retiree"},
        ).status_code
        == 200
    )
    assert (
        client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": "terminee"}).status_code
        == 200
    )

    loyalty = client.get("/api/engagement/loyalty/me", headers=cust_headers)
    assert loyalty.status_code == 200
    assert loyalty.json()["completed_orders_count"] == 1
    assert len(loyalty.json()["rewards"]) == 1
    assert loyalty.json()["rewards"][0]["description"] == "Un gâteau miniature offert"


def test_operational_error_cases_and_permissions(client):
    """Vérifie les cas limites, erreurs de validation et restrictions RBAC des modules opérationnels."""
    admin_headers = _login_admin(client)

    # Création d'un vendeur pour tester les permissions
    client.post(
        "/api/users",
        headers=admin_headers,
        json={"full_name": "Vendeur Test", "email": "vendeur@bakery.com", "password": "Password123!", "role_codes": ["commercial"]},
    )
    seller_token = client.post(
        "/api/auth/staff/login", json={"email": "vendeur@bakery.com", "password": "Password123!"}
    ).json()["access_token"]
    seller_headers = {"Authorization": f"Bearer {seller_token}"}

    # Un vendeur ne peut pas modifier les paramètres de l'atelier ni créer une zone tarifaire
    assert client.patch("/api/settings", headers=seller_headers, json={"shop_name": "Hack"}).status_code == 403
    assert (
        client.post("/api/deliveries/zones", headers=seller_headers, json={"name": "Zone X", "fee": "1000.00"}).status_code
        == 403
    )

    # Doublons fournisseur, zone et livreur rejetés (409)
    assert client.post("/api/suppliers", headers=admin_headers, json={"name": "Fournisseur Unique"}).status_code == 201
    assert client.post("/api/suppliers", headers=admin_headers, json={"name": "Fournisseur Unique"}).status_code == 409

    zone_id = client.post(
        "/api/deliveries/zones", headers=admin_headers, json={"name": "Cadjehoun", "fee": "1500.00"}
    ).json()["id"]
    assert (
        client.post("/api/deliveries/zones", headers=admin_headers, json={"name": "Cadjehoun", "fee": "1500.00"}).status_code
        == 409
    )
    # Désactivation de la zone puis tentative de commande sur zone inactive (404)
    client.patch(f"/api/deliveries/zones/{zone_id}", headers=admin_headers, json={"is_active": False})

    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Biscuits", "slug": "biscuits"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Sable", "slug": "sable", "base_price": "3000.00"},
    ).json()["id"]
    ing_id = client.post(
        "/api/recipes/ingredients",
        headers=admin_headers,
        json={"name": "Oeufs", "unit": "piece", "unit_cost": "100.00", "current_stock": "2.000", "min_stock_alert": "1.000"},
    ).json()["id"]
    client.post(
        "/api/recipes",
        headers=admin_headers,
        json={"product_id": prod_id, "items": [{"ingredient_id": ing_id, "quantity": "5.000"}]},
    )

    reg = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Luc", "last_name": "Dossou", "phone": "+22997333444", "password": "Password123!"},
    )
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    # Commande sur zone inactive refusée (404)
    inactive_zone_order = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {"recipient_name": "Luc", "recipient_phone": "+22997333444", "address": "Rue 1", "zone_id": zone_id},
        },
    )
    assert inactive_zone_order.status_code == 404

    # Déstockage automatique refusé si stock insuffisant (2 dispo < 5 requis)
    order_id = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()["id"]
    client.patch(f"/api/orders/{order_id}/status", headers=admin_headers, json={"status": "confirmee"})
    insufficient = client.patch(
        f"/api/orders/{order_id}/status",
        headers=admin_headers,
        json={"status": "en_preparation", "auto_deduct_stock": True},
    )
    assert insufficient.status_code == 400
    assert client.get(f"/api/orders/{order_id}", headers=admin_headers).json()["status"] == "confirmee"

    # Avis hors bornes (note = 6) rejeté (422) et favori inexistant rejeté (404)
    assert (
        client.post("/api/engagement/reviews", headers=cust_headers, json={"product_id": prod_id, "rating": 6}).status_code
        == 422
    )
    assert client.delete(f"/api/engagement/favorites/{prod_id}", headers=cust_headers).status_code == 404
