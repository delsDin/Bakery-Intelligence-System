"""Tests automatisés des deux assistants intelligents (client et personnel).

Couvre toutes les intentions de l'assistant client (mode visiteur public et mode
client connecté), l'isolation des données personnelles entre clients, le blocage
de l'assistant personnel aux non-autorisés (401/403), la matrice RBAC des quatre
rôles de l'atelier et la journalisation dans audit_logs.
"""

from datetime import date, datetime, timedelta, timezone

from app.core.config import settings


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    """Authentifie un membre du personnel et retourne les en-têtes Bearer."""
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_customer_assistant_public_and_authenticated(client):
    """Valide toutes les intentions de l'assistant client et l'isolation entre clients."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Préparation catalogue, zone de livraison et promotion active
    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Gateaux", "slug": "gateaux"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Foret Noire", "slug": "foret-noire", "base_price": "16000.00"},
    ).json()["id"]
    client.post(
        "/api/deliveries/zones",
        headers=admin_headers,
        json={"name": "Fidjrosse", "fee": "1500.00", "estimated_minutes": 30},
    )
    now = datetime.now(timezone.utc)
    client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Promo Week-end",
            "code": "WEEKEND15",
            "discount_type": "percentage",
            "discount_value": "15.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=3)).isoformat(),
        },
    )

    # Validation d'entrée : question trop courte refusée (422)
    assert client.post("/api/assistant/customer", json={"question": "a"}).status_code == 422

    # Visiteur public : catalogue, promotions, livraison, recommandations, aide générale
    cat_ans = client.post("/api/assistant/customer", json={"question": "Quel est le prix du gâteau Foret Noire ?"}).json()
    assert cat_ans["assistant"] == "customer"
    assert cat_ans["intent"] == "catalog_search"
    assert "Foret Noire" in cat_ans["answer"]

    promo_ans = client.post("/api/assistant/customer", json={"question": "Avez-vous des promotions en cours ?"}).json()
    assert promo_ans["intent"] == "promotions"
    assert "WEEKEND15" in promo_ans["answer"]

    deliv_ans = client.post("/api/assistant/customer", json={"question": "Quels sont vos frais de livraison ?"}).json()
    assert deliv_ans["intent"] == "delivery_and_info"
    assert "Fidjrosse" in deliv_ans["answer"]

    rec_ans = client.post("/api/assistant/customer", json={"question": "Que me recommandez-vous ?"}).json()
    assert rec_ans["intent"] == "recommendations"
    assert len(rec_ans["data"]["products"]) == 1

    help_ans = client.post("/api/assistant/customer", json={"question": "Bonjour !"}).json()
    assert help_ans["intent"] == "general_help"

    # Visiteur non connecté demandant ses commandes : demande de connexion sans fuite de données
    anon_orders = client.post("/api/assistant/customer", json={"question": "Où en est ma commande ?"}).json()
    assert anon_orders["intent"] == "customer_orders_auth_required"
    assert anon_orders["data"]["requires_login"] is True

    # Deux clients distincts pour vérifier l'isolation stricte
    c1_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Binta", "last_name": "Kone", "phone": "+22997101010", "password": "Password123!"},
    ).json()["access_token"]
    c1_headers = {"Authorization": f"Bearer {c1_token}"}

    c2_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Eric", "last_name": "Sossou", "phone": "+22997202020", "password": "Password123!"},
    ).json()["access_token"]
    c2_headers = {"Authorization": f"Bearer {c2_token}"}

    order = client.post(
        "/api/orders/customer",
        headers=c1_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()

    # C1 voit sa commande, C2 ne voit aucune commande
    c1_orders_ans = client.post(
        "/api/assistant/customer",
        headers=c1_headers,
        json={"question": "Quel est le statut de mes commandes ?"},
    ).json()
    assert c1_orders_ans["intent"] == "customer_orders"
    assert order["reference"] in c1_orders_ans["answer"]

    c2_orders_ans = client.post(
        "/api/assistant/customer",
        headers=c2_headers,
        json={"question": "Où en sont mes commandes ?"},
    ).json()
    assert c2_orders_ans["intent"] == "customer_orders"
    assert c2_orders_ans["data"]["orders"] == []

    # Fidélité côté client connecté
    loy_ans = client.post(
        "/api/assistant/customer",
        headers=c1_headers,
        json={"question": "Où en sont mes récompenses de fidélité ?"},
    ).json()
    assert loy_ans["intent"] == "customer_loyalty"
    assert loy_ans["data"]["completed_orders_count"] == 0


def test_staff_assistant_intents_and_rbac_isolation(client):
    """Valide l'assistant personnel, la sécurité 401/403 et le cloisonnement des 4 rôles."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Non authentifié -> 401
    assert client.post("/api/assistant/staff", json={"question": "Quelles sont les alertes de stock ?"}).status_code == 401

    # Client sur l'assistant personnel -> 403
    cust_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Client", "last_name": "Test", "phone": "+22997303030", "password": "Password123!"},
    ).json()["access_token"]
    cust_headers = {"Authorization": f"Bearer {cust_token}"}
    assert (
        client.post("/api/assistant/staff", headers=cust_headers, json={"question": "Chiffre d'affaires ?"}).status_code
        == 403
    )

    # Création des 3 autres rôles personnel
    for name, email, role in [
        ("Comm Assist", "comm_a@bakery.com", "commercial"),
        ("Prod Assist", "prod_a@bakery.com", "production"),
        ("Stock Assist", "stock_a@bakery.com", "stocks_finances"),
    ]:
        client.post(
            "/api/users",
            headers=admin_headers,
            json={"full_name": name, "email": email, "password": "Password123!", "role_codes": [role]},
        )
    comm_headers = _login_staff(client, "comm_a@bakery.com", "Password123!")
    prod_headers = _login_staff(client, "prod_a@bakery.com", "Password123!")
    stock_headers = _login_staff(client, "stock_a@bakery.com", "Password123!")

    # Données métier : ingrédient sous seuil, produit, recette, commande, dépense
    ing_id = client.post(
        "/api/recipes/ingredients",
        headers=admin_headers,
        json={"name": "Vanille", "unit": "kg", "unit_cost": "5000.00", "current_stock": "0.500", "min_stock_alert": "1.000"},
    ).json()["id"]
    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Cakes", "slug": "cakes-a"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Cake Vanille", "slug": "cake-vanille-a", "base_price": "12000.00"},
    ).json()["id"]
    client.post(
        "/api/recipes",
        headers=admin_headers,
        json={"product_id": prod_id, "items": [{"ingredient_id": ing_id, "quantity": "0.200"}]},
    )
    order = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 2}]},
    ).json()
    client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": "confirmee"})
    client.post(
        "/api/expenses",
        headers=stock_headers,
        json={"category": "energie", "description": "Electricite", "amount": "8000.00", "expense_date": date.today().isoformat()},
    )

    # Admin a accès à toutes les intentions
    assert client.post("/api/assistant/staff", headers=admin_headers, json={"question": "Quelles sont les alertes de stock ?"}).json()["intent"] == "stock_alerts"
    assert client.post("/api/assistant/staff", headers=admin_headers, json={"question": "Quels sont les besoins de production ?"}).json()["intent"] == "production_needs"
    assert client.post("/api/assistant/staff", headers=admin_headers, json={"question": "Quel est le chiffre d'affaires du mois ?"}).json()["intent"] == "financial_summary"
    assert client.post("/api/assistant/staff", headers=admin_headers, json={"question": "Combien de commandes en attente ?"}).json()["intent"] == "orders_overview"
    assert client.post("/api/assistant/staff", headers=admin_headers, json={"question": "Quelle est la segmentation RFM ?"}).json()["intent"] == "rfm_segments"
    assert client.post("/api/assistant/staff", headers=admin_headers, json={"question": "Performance des promotions ?"}).json()["intent"] == "promotions_performance"
    assert client.post("/api/assistant/staff", headers=admin_headers, json={"question": "Prévisions de ventes semaine prochaine ?"}).json()["intent"] == "sales_forecast"
    assert client.post("/api/assistant/staff", headers=admin_headers, json={"question": "Prévisions d'achats d'ingrédients ?"}).json()["intent"] == "ingredient_forecast"
    assert client.post("/api/assistant/staff", headers=admin_headers, json={"question": "Aide-moi"}).json()["intent"] == "staff_help"

    # Cloisonnement par rôle :
    # Production bloqué sur finances et RFM, autorisé sur stocks
    assert client.post("/api/assistant/staff", headers=prod_headers, json={"question": "Quel est le chiffre d'affaires ?"}).json()["intent"] == "forbidden"
    assert client.post("/api/assistant/staff", headers=prod_headers, json={"question": "Segments RFM ?"}).json()["intent"] == "forbidden"
    assert client.post("/api/assistant/staff", headers=prod_headers, json={"question": "Alertes de stock ?"}).json()["intent"] == "stock_alerts"

    # Commercial bloqué sur stocks, autorisé sur finances sans voir total_expenses
    assert client.post("/api/assistant/staff", headers=comm_headers, json={"question": "Alertes de stock ?"}).json()["intent"] == "forbidden"
    comm_fin = client.post("/api/assistant/staff", headers=comm_headers, json={"question": "Quel est le chiffre d'affaires ?"}).json()
    assert comm_fin["intent"] == "financial_summary"
    assert comm_fin["data"]["total_expenses"] is None

    # Stocks/Finances voit total_expenses mais est bloqué sur RFM
    stock_fin = client.post("/api/assistant/staff", headers=stock_headers, json={"question": "Quel est le chiffre d'affaires ?"}).json()
    assert stock_fin["data"]["total_expenses"] == 8000.0
    assert client.post("/api/assistant/staff", headers=stock_headers, json={"question": "Segments RFM ?"}).json()["intent"] == "forbidden"

    # Journalisation dans audit_logs vérifiée
    audit_logs = client.get("/api/audit-logs?action=ask_staff_assistant", headers=admin_headers).json()
    assert len(audit_logs) >= 5

