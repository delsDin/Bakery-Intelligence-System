"""Tests d'indexation des clés étrangères, permissions, OpenAPI et fiabilité des prévisions.

Vérifie l'indexation complète des clés étrangères, l'élimination totale de
require_roles dans les routeurs, le rate limiting du suivi invité, le typage
OpenAPI et la pagination des collections, ainsi que la qualification de
fiabilité des prévisions.
"""

from decimal import Decimal
from pathlib import Path
import re

from app.core.config import settings
from app.core.rate_limit import guest_order_rate_limiter
from app.models import Base
from app.modules.analytics_ml.ml_service import (
    _classify_forecast_reliability,
    _compute_naive_baseline_mae,
)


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


def test_all_foreign_keys_are_indexed():
    """Vérifie qu'aucune clé étrangère n'est laissée sans index sur les 37 tables."""
    unindexed: list[tuple[str, str]] = []
    for tname, table in Base.metadata.tables.items():
        indexed_cols: set[str] = set()
        for idx in table.indexes:
            cols = [c.name for c in idx.columns]
            if cols:
                indexed_cols.add(cols[0])
        for col in table.columns:
            if col.primary_key or col.index or col.unique:
                indexed_cols.add(col.name)
        for fk in table.foreign_keys:
            if fk.parent.name not in indexed_cols:
                unindexed.append((tname, fk.parent.name))
    assert unindexed == []


def test_zero_require_roles_remaining_and_guest_tracking_rate_limited(client, monkeypatch):
    """Vérifie la bascule intégrale vers require_permission et le rate limiting du suivi invité."""
    modules_dir = Path(__file__).resolve().parents[2] / "app" / "modules"
    offenders: list[str] = []
    for router_file in modules_dir.rglob("*router*.py"):
        content = router_file.read_text(encoding="utf-8")
        if re.search(r"Depends\(require_roles\(", content):
            offenders.append(str(router_file))
    assert offenders == []

    # Vérification du rate limiting sur GET /api/deliveries/order/{id}/tracking?guest_token=...
    headers = _admin_headers(client)
    cat_id = client.post("/api/categories", headers=headers, json={"name": "Suivi Invité", "slug": "suivi-invite"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=headers,
        json={"category_id": cat_id, "name": "Cake Invité", "slug": "cake-invite", "base_price": "5000", "min_prep_hours": 0},
    ).json()["id"]
    order = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Jean",
            "guest_last_name": "Invite",
            "guest_phone": "+22997881122",
            "reception_mode": "livraison",
            "delivery": {
                "recipient_name": "Jean Invite",
                "recipient_phone": "+22997881122",
                "address": "Cotonou",
            },
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    ).json()
    order_id = order["id"]

    monkeypatch.setattr(guest_order_rate_limiter, "_max_requests", 2)
    ip_headers = {"X-Forwarded-For": "203.0.113.55"}
    assert client.get(f"/api/deliveries/order/{order_id}/tracking?guest_token=faux1", headers=ip_headers).status_code == 403
    assert client.get(f"/api/deliveries/order/{order_id}/tracking?guest_token=faux2", headers=ip_headers).status_code == 403
    assert client.get(f"/api/deliveries/order/{order_id}/tracking?guest_token=faux3", headers=ip_headers).status_code == 429


def test_openapi_json_endpoints_typed_and_collections_paginated(client):
    """Vérifie le typage OpenAPI des endpoints JSON clés et la pagination des collections."""
    spec = client.get("/openapi.json").json()
    paths = spec["paths"]

    typed_targets = [
        ("get", "/health"),
        ("get", "/api/modules"),
        ("get", "/api/modules/manifest"),
        ("get", "/api/users/permissions"),
        ("post", "/api/audit-logs/retention/run"),
        ("post", "/api/auth/staff/logout-all"),
        ("get", "/api/analytics/dashboard"),
        ("get", "/api/analytics/forecasts/sales"),
        ("get", "/api/analytics/forecasts/ingredients"),
        ("get", "/api/analytics/data-readiness"),
        ("get", "/api/tracking/analytics/summary"),
        ("get", "/api/deliveries/order/{order_id}/tracking"),
        ("get", "/api/recipes/production-needs"),
        ("get", "/api/assistant/staff/actions"),
    ]
    for method, path in typed_targets:
        op = paths[path][method]
        ok = op["responses"].get("200") or op["responses"].get("201")
        schema = ok["content"]["application/json"]["schema"]
        assert ("$ref" in schema) or (schema.get("type") == "array" and "$ref" in schema.get("items", {})), (
            f"Schéma non typé pour {method.upper()} {path}: {schema}"
        )

    paginated_collections = [
        "/api/users",
        "/api/categories",
        "/api/deliveries/couriers",
        "/api/deliveries/courier/mine",
        "/api/engagement/favorites",
        "/api/media/gallery",
        "/api/assistant/staff/actions",
        "/api/inventory/alerts",
    ]
    for path in paginated_collections:
        qnames = {p["name"] for p in paths[path]["get"].get("parameters", []) if p.get("in") == "query"}
        assert {"skip", "limit"}.issubset(qnames), f"Pagination manquante sur GET {path}"


def test_forecasts_expose_reliability_tier_bounds_and_baseline(client):
    """Vérifie la qualification de fiabilité, les bornes d'incertitude et la baseline naïve."""
    headers = _admin_headers(client)
    cat_id = client.post("/api/categories", headers=headers, json={"name": "Viennoiserie Fiabilité", "slug": "viennoiserie-fiabilite"}).json()["id"]
    ing_id = client.post(
        "/api/recipes/ingredients",
        headers=headers,
        json={"name": "Beurre Fiabilité", "unit": "kg", "unit_cost": "4000", "current_stock": "5.000"},
    ).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=headers,
        json={"category_id": cat_id, "name": "Croissant Fiabilité", "slug": "croissant-fiabilite", "base_price": "1500", "min_prep_hours": 0},
    ).json()["id"]
    client.post(
        "/api/recipes",
        headers=headers,
        json={"product_id": prod_id, "yield_quantity": 1, "items": [{"ingredient_id": ing_id, "quantity": "0.200"}]},
    )
    cust_id = client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Lina", "last_name": "Client", "phone": "+22997994433"},
    ).json()["id"]
    client.post(
        "/api/orders",
        headers=headers,
        json={
            "customer_id": cust_id,
            "channel": "web",
            "reception_mode": "retrait",
            "items": [{"product_id": prod_id, "quantity": 4}],
        },
    )

    sales_fc = client.get("/api/analytics/forecasts/sales?horizon_days=7", headers=headers)
    assert sales_fc.status_code == 200
    pred = sales_fc.json()[0]
    assert pred["reliability_tier"] == "insuffisant"
    assert pred["reliability_warning"] is not None
    assert pred["predicted_units_min"] <= pred["predicted_units"] <= pred["predicted_units_max"]

    ing_fc = client.get("/api/analytics/forecasts/ingredients?horizon_days=7", headers=headers)
    assert ing_fc.status_code == 200
    assert ing_fc.json()[0]["reliability_tier"] == "insuffisant"
    assert ing_fc.json()[0]["reliability_warning"] is not None

    # Vérification unitaire de la baseline naïve et des 4 paliers de fiabilité
    baseline = _compute_naive_baseline_mae([10.0, 12.0, 11.0, 13.0, 12.0, 14.0, 13.0, 15.0, 14.0])
    assert baseline is not None and baseline > Decimal("0")

    t1, _, w1 = _classify_forecast_reliability(3, None, None, None)
    assert t1 == "insuffisant" and w1 is not None
    t2, _, w2 = _classify_forecast_reliability(10, Decimal("1.0"), Decimal("15.0"), Decimal("2.0"))
    assert t2 == "faible" and w2 is not None
    t3, beats3, _ = _classify_forecast_reliability(20, Decimal("1.0"), Decimal("15.0"), Decimal("2.0"))
    assert t3 == "moyenne" and beats3 is True
    t4, beats4, w4 = _classify_forecast_reliability(35, Decimal("1.0"), Decimal("12.0"), Decimal("2.0"))
    assert t4 == "elevee" and beats4 is True and w4 is None


def test_openapi_tags_aligned_binary_exports_assistant_perm_rgpd_and_healthcheck(client):
    """Vérifie l'alignement des tags OpenAPI, les exports binaires, ASSISTANT_STAFF_USE, RGPD et healthcheck."""
    spec = client.get("/openapi.json").json()
    declared_tags = {t["name"] for t in spec.get("tags", [])}
    used_tags: set[str] = set()
    for methods in spec["paths"].values():
        for op in methods.values():
            used_tags.update(op.get("tags", []))
    assert used_tags - declared_tags == set()
    assert declared_tags - used_tags == set()

    # Les 3 exports exposent explicitement text/csv et xlsx dans OpenAPI
    for export_path in (
        "/api/analytics/exports/orders",
        "/api/analytics/exports/profitability",
        "/api/analytics/exports/expenses",
    ):
        content_types = spec["paths"][export_path]["get"]["responses"]["200"]["content"]
        assert "text/csv" in content_types
        assert "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" in content_types

    # Un utilisateur uniquement livreur est refusé (403) sur /api/assistant/staff
    admin_headers = _admin_headers(client)
    client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Livreur Assistant Check",
            "email": "livreur.asst@bakery.com",
            "password": "Password123!",
            "role_codes": ["livreur"],
        },
    )
    liv_tok = client.post(
        "/api/auth/staff/login",
        json={"email": "livreur.asst@bakery.com", "password": "Password123!"},
    ).json()["access_token"]
    liv_headers = {"Authorization": f"Bearer {liv_tok}"}
    denied_asst = client.post("/api/assistant/staff", headers=liv_headers, json={"question": "Résumé ventes"})
    assert denied_asst.status_code == 403
    assert "assistants_whatsapp:staff:use" in denied_asst.json()["detail"]

    # Anonymisation RGPD comportementale par le client connecté
    reg = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Clara",
            "last_name": "Rgpd",
            "phone": "+22997776655",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    ev = client.post(
        "/api/tracking/events",
        headers=cust_headers,
        json={
            "session_id": "sess-rgpd-1",
            "event_type": "search",
            "search_query": "tarte fraise",
        },
    )
    assert ev.status_code == 201
    anon_resp = client.delete("/api/tracking/me", headers=cust_headers)
    assert anon_resp.status_code == 200
    assert anon_resp.json()["anonymized_events_count"] == 1

    # Vérification du healthcheck backend dans docker-compose.prod.yml
    compose_prod = (
        Path(__file__).resolve().parents[3] / "deployment" / "docker-compose.prod.yml"
    ).read_text(encoding="utf-8")
    backend_block = compose_prod.split("backend:", 1)[1].split("caddy:", 1)[0]
    assert "healthcheck:" in backend_block
    assert "http://127.0.0.1:8000/health" in backend_block

