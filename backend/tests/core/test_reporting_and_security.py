"""Tests automatisés des exports CSV/Excel, en-têtes de sécurité et logs JSON.

Couvre tous les formats d'export (CSV et XLSX) pour les commandes, la
rentabilité et les dépenses, les filtres, la matrice complète des permissions
RBAC, les erreurs de validation, les en-têtes de sécurité HTTP et la
sérialisation JSON des journaux applicatifs.
"""

from datetime import date
from io import BytesIO
import json
import logging

from openpyxl import load_workbook

from app.core.config import settings
from app.core.logging import JsonLogFormatter


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    """Authentifie un membre du personnel et retourne les en-têtes Bearer."""
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_security_headers_and_request_id(client, monkeypatch):
    """Vérifie la présence des en-têtes de sécurité HTTP et la propagation de X-Request-ID."""
    resp = client.get("/health", headers={"X-Request-ID": "req-test-123"})
    assert resp.status_code == 200
    assert resp.headers["X-Request-ID"] == "req-test-123"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "camera=()" in resp.headers["Permissions-Policy"]
    assert "Strict-Transport-Security" not in resp.headers

    # En production, HSTS doit être activé
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    prod_resp = client.get("/health")
    assert prod_resp.status_code == 200
    assert "max-age=31536000" in prod_resp.headers["Strict-Transport-Security"]


def test_json_log_formatter_output():
    """Vérifie que le formateur de logs produit un objet JSON valide et complet."""
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="bakery_api",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="http_request",
        args=(),
        exc_info=None,
    )
    record.request_id = "abc123"
    record.method = "GET"
    record.path = "/health"
    record.status_code = 200
    record.duration_ms = 4.25

    parsed = json.loads(formatter.format(record))
    assert parsed["level"] == "INFO"
    assert parsed["message"] == "http_request"
    assert parsed["request_id"] == "abc123"
    assert parsed["method"] == "GET"
    assert parsed["status_code"] == 200
    assert parsed["duration_ms"] == 4.25
    assert "timestamp" in parsed


def test_exports_csv_xlsx_filters_and_rbac_matrix(client):
    """Valide les exports CSV/XLSX, les filtres et les permissions par rôle."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Création de 3 comptes staff (commercial, production, stocks_finances)
    for name, email, role in [
        ("Vendeur Export", "comm@bakery.com", "commercial"),
        ("Prod Export", "prod@bakery.com", "production"),
        ("Stock Export", "stock@bakery.com", "stocks_finances"),
    ]:
        resp = client.post(
            "/api/users",
            headers=admin_headers,
            json={"full_name": name, "email": email, "password": "Password123!", "role_codes": [role]},
        )
        assert resp.status_code == 201

    comm_headers = _login_staff(client, "comm@bakery.com", "Password123!")
    prod_headers = _login_staff(client, "prod@bakery.com", "Password123!")
    stock_headers = _login_staff(client, "stock@bakery.com", "Password123!")

    # Compte client
    reg = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Jean", "last_name": "Ahouansou", "phone": "+22997888999", "password": "Password123!"},
    )
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    # Données métier : catégorie, produit, ingrédient, recette, commande web, commande annulée, dépense
    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Cakes", "slug": "cakes"}
    ).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Cake Marbre", "slug": "cake-marbre", "base_price": "10000.00"},
    ).json()["id"]
    ing_id = client.post(
        "/api/recipes/ingredients",
        headers=admin_headers,
        json={"name": "Sucre", "unit": "kg", "unit_cost": "1000.00", "current_stock": "10.000", "min_stock_alert": "1.000"},
    ).json()["id"]
    client.post(
        "/api/recipes",
        headers=admin_headers,
        json={"product_id": prod_id, "items": [{"ingredient_id": ing_id, "quantity": "2.000"}]},
    )

    o1 = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 2}]},
    ).json()
    o2 = client.post(
        "/api/orders",
        headers=comm_headers,
        json={"customer_id": o1["customer_id"], "channel": "whatsapp", "reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()
    # Annulation de o2 pour vérifier son exclusion du calcul de rentabilité
    client.patch(f"/api/orders/{o2['id']}/status", headers=admin_headers, json={"status": "annulee"})

    client.post(
        "/api/expenses",
        headers=stock_headers,
        json={"category": "energie", "description": "Gaz four", "amount": "5000.00", "expense_date": date.today().isoformat()},
    )

    # Export commandes CSV filtré par canal web
    orders_csv = client.get("/api/analytics/exports/orders?format=csv&channel=web", headers=comm_headers)
    assert orders_csv.status_code == 200
    assert "text/csv" in orders_csv.headers["content-type"]
    csv_text = orders_csv.content.decode("utf-8-sig")
    assert o1["reference"] in csv_text
    assert o2["reference"] not in csv_text

    # Export commandes XLSX valide et lisible par openpyxl
    orders_xlsx = client.get("/api/analytics/exports/orders?format=xlsx", headers=stock_headers)
    assert orders_xlsx.status_code == 200
    wb = load_workbook(BytesIO(orders_xlsx.content))
    ws = wb["Commandes"]
    assert ws.max_row == 3  # 1 ligne en-tête + 2 commandes
    assert ws["A1"].font.bold is True

    # Export rentabilité XLSX : o2 annulée exclue => 2 unités, CA 20000, coût 4000, marge 16000 (80%)
    prof_xlsx = client.get("/api/analytics/exports/profitability?format=xlsx", headers=stock_headers)
    assert prof_xlsx.status_code == 200
    wb_prof = load_workbook(BytesIO(prof_xlsx.content))
    ws_prof = wb_prof["Rentabilite"]
    assert ws_prof.max_row == 2
    assert ws_prof["A2"].value == "Cake Marbre"
    assert ws_prof["B2"].value == 2
    assert ws_prof["C2"].value == 20000.0
    assert ws_prof["D2"].value == 4000.0
    assert ws_prof["E2"].value == 16000.0
    assert ws_prof["F2"].value == 80.0

    # Export dépenses CSV et XLSX
    exp_csv = client.get("/api/analytics/exports/expenses?format=csv&category=energie", headers=stock_headers)
    assert exp_csv.status_code == 200
    assert "Gaz four" in exp_csv.content.decode("utf-8-sig")

    exp_xlsx = client.get("/api/analytics/exports/expenses?format=xlsx", headers=admin_headers)
    assert exp_xlsx.status_code == 200
    assert load_workbook(BytesIO(exp_xlsx.content))["Depenses"].max_row == 2

    # Format invalide rejeté (422)
    assert client.get("/api/analytics/exports/orders?format=pdf", headers=admin_headers).status_code == 422

    # Matrice RBAC : client et production refusés partout, commercial refusé sur rentabilité/dépenses
    for path in (
        "/api/analytics/exports/orders",
        "/api/analytics/exports/profitability",
        "/api/analytics/exports/expenses",
    ):
        assert client.get(path, headers=cust_headers).status_code == 403
        assert client.get(path, headers=prod_headers).status_code == 403

    assert client.get("/api/analytics/exports/profitability", headers=comm_headers).status_code == 403
    assert client.get("/api/analytics/exports/expenses", headers=comm_headers).status_code == 403

