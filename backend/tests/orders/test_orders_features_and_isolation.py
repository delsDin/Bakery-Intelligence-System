"""Tests des fonctionnalités avancées, filtres, calendrier, devis et isolation modulaire des commandes.

Couvre l'annulation autonome client, le chiffrage des commandes sur mesure,
l'en-tête X-Total-Count et les filtres de recherche/dates/impayés, le contrôle
des dates passées et jours de fermeture atelier, l'exclusivité des options par
type, la traçabilité order_id des mouvements de stock et les garde-fous lorsque
les modules optionnels sont désactivés.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.core.modules import module_registry
from app.models import (
    Customer,
    DiscountType,
    Payment,
    PaymentMethod,
    PaymentStatus,
    Promotion,
    ShopSettings,
    StockMovement,
    StockMovementType,
    UserBehaviorEvent,
)


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _register_customer(client, first_name: str, last_name: str, phone: str) -> dict[str, str]:
    resp = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": first_name,
            "last_name": last_name,
            "phone": phone,
            "password": "Password123!",
        },
    )
    assert resp.status_code == 201
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _seed_product(client, admin_headers: dict[str, str], suffix: str, options: list[dict] | None = None) -> tuple[int, list[int]]:
    cat = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": f"Cat Adv {suffix}", "slug": f"cat-adv-{suffix}"},
    )
    assert cat.status_code == 201
    payload: dict = {
        "category_id": cat.json()["id"],
        "name": f"Tarte Adv {suffix}",
        "slug": f"tarte-adv-{suffix}",
        "base_price": "8000.00",
        "min_prep_hours": 0,
    }
    if options:
        payload["options"] = options
    prod = client.post("/api/products", headers=admin_headers, json=payload)
    assert prod.status_code == 201
    data = prod.json()
    return data["id"], [o["id"] for o in data.get("options", [])]


def test_customer_self_cancel_endpoint_and_isolation(client):
    """Permet au client d'annuler ses commandes nouvelle/confirmée et bloque au-delà ou sur autrui."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id, _ = _seed_product(client, admin_headers, "selfcancel")
    h_alice = _register_customer(client, "Alice", "Cancel", "+22997810001")
    h_bob = _register_customer(client, "Bob", "Autre", "+22997810002")

    # 1. Annulation au statut nouvelle -> 200
    o1 = client.post(
        "/api/orders/customer",
        headers=h_alice,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()
    # Bob ne peut pas annuler la commande d'Alice -> 404
    assert client.post(f"/api/orders/customer/mine/{o1['id']}/cancel", headers=h_bob).status_code == 404

    r1 = client.post(f"/api/orders/customer/mine/{o1['id']}/cancel", headers=h_alice)
    assert r1.status_code == 200
    assert r1.json()["status"] == "annulee"
    assert "unit_cost_snapshot" not in r1.json()["items"][0]

    # 2. Annulation au statut confirmee -> 200
    o2 = client.post(
        "/api/orders/customer",
        headers=h_alice,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()
    assert client.patch(f"/api/orders/{o2['id']}/status", headers=admin_headers, json={"status": "confirmee"}).status_code == 200
    r2 = client.post(f"/api/orders/customer/mine/{o2['id']}/cancel", headers=h_alice)
    assert r2.status_code == 200
    assert r2.json()["status"] == "annulee"

    # 3. En préparation -> refus 400
    o3 = client.post(
        "/api/orders/customer",
        headers=h_alice,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()
    assert client.patch(f"/api/orders/{o3['id']}/status", headers=admin_headers, json={"status": "confirmee"}).status_code == 200
    assert client.patch(f"/api/orders/{o3['id']}/status", headers=admin_headers, json={"status": "en_preparation"}).status_code == 200
    assert client.post(f"/api/orders/customer/mine/{o3['id']}/cancel", headers=h_alice).status_code == 400


def test_custom_order_quote_recalculates_totals_and_blocks_catalog_lines(client):
    """Vérifie le chiffrage staff d'une commande sur mesure et les garde-fous associés."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id, _ = _seed_product(client, admin_headers, "quote")
    h_cust = _register_customer(client, "Fatou", "Devis", "+22997820001")

    baker_resp = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Boulanger Quote",
            "email": "baker.quote@bakery.com",
            "password": "Password123!",
            "role_codes": ["production"],
        },
    )
    assert baker_resp.status_code == 201
    baker_headers = _login_staff(client, "baker.quote@bakery.com", "Password123!")

    # Commande mixte : 1 produit catalogue (8000) + 2 gâteaux sur mesure (0.00 initial)
    order = client.post(
        "/api/orders/customer",
        headers=h_cust,
        json={
            "reception_mode": "retrait",
            "items": [
                {"product_id": prod_id, "quantity": 1},
                {
                    "product_id": None,
                    "custom_product_name": "Wedding Cake 3 étages",
                    "custom_specifications": "Vanille fraise",
                    "quantity": 2,
                },
            ],
        },
    ).json()
    catalog_item = next(i for i in order["items"] if i["product_id"] is not None)
    custom_item = next(i for i in order["items"] if i["product_id"] is None)
    assert Decimal(order["total_amount"]) == Decimal("8000.00")

    # Production n'a pas orders:create -> 403
    assert (
        client.patch(
            f"/api/orders/{order['id']}/quote",
            headers=baker_headers,
            json={"items": [{"order_item_id": custom_item["id"], "unit_price": "15000.00"}]},
        ).status_code
        == 403
    )

    # Tentative de chiffrer une ligne catalogue -> 400
    assert (
        client.patch(
            f"/api/orders/{order['id']}/quote",
            headers=admin_headers,
            json={"items": [{"order_item_id": catalog_item["id"], "unit_price": "5000.00"}]},
        ).status_code
        == 400
    )

    # Chiffrage valide de la ligne sur mesure (2 * 15000 = 30000 + 8000 = 38000)
    quoted = client.patch(
        f"/api/orders/{order['id']}/quote",
        headers=admin_headers,
        json={
            "items": [
                {
                    "order_item_id": custom_item["id"],
                    "unit_price": "15000.00",
                    "unit_cost_snapshot": "6000.00",
                    "options_summary": "3 étages validé par chef",
                }
            ]
        },
    )
    assert quoted.status_code == 200
    q_data = quoted.json()
    assert Decimal(q_data["subtotal_amount"]) == Decimal("38000.00")
    assert Decimal(q_data["total_amount"]) == Decimal("38000.00")
    assert Decimal(q_data["balance_due"]) == Decimal("38000.00")
    q_custom = next(i for i in q_data["items"] if i["id"] == custom_item["id"])
    assert Decimal(q_custom["unit_cost_snapshot"]) == Decimal("6000.00")
    assert q_custom["options_summary"] == "3 étages validé par chef"

    # Après mise en préparation, le devis est figé -> 400
    assert client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": "confirmee"}).status_code == 200
    assert client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": "en_preparation"}).status_code == 200
    assert (
        client.patch(
            f"/api/orders/{order['id']}/quote",
            headers=admin_headers,
            json={"items": [{"order_item_id": custom_item["id"], "unit_price": "12000.00"}]},
        ).status_code
        == 400
    )


def test_orders_listing_total_count_header_and_filters(client):
    """Vérifie X-Total-Count, la recherche q avec échappement LIKE, les dates, mode et impayés."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id, _ = _seed_product(client, admin_headers, "filters")
    h_c1 = _register_customer(client, "Zainab", "Filtre", "+22997830001")
    h_c2 = _register_customer(client, "Kossi", "Autre", "+22997830002")

    o1 = client.post(
        "/api/orders/customer",
        headers=h_c1,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()
    o2 = client.post(
        "/api/orders/customer",
        headers=h_c1,
        json={
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Zainab Filtre",
                "recipient_phone": "+22997830001",
                "address": "Cotonou Cadjehoun",
                "fee": "1000.00",
            },
        },
    ).json()
    client.post(
        "/api/orders/customer",
        headers=h_c2,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    )

    # Paiement intégral de o1 afin de distinguer unpaid_only
    assert (
        client.post(
            "/api/payments",
            headers=admin_headers,
            json={"order_id": o1["id"], "amount": "8000.00", "method": "especes"},
        ).status_code
        == 201
    )

    # En-tête X-Total-Count côté client paginé
    mine_page = client.get("/api/orders/customer/mine?limit=1", headers=h_c1)
    assert mine_page.status_code == 200
    assert len(mine_page.json()) == 1
    assert mine_page.headers.get("X-Total-Count") == "2"

    # Filtre q par prénom, référence et échappement du joker '%'
    by_name = client.get("/api/orders?q=zainab", headers=admin_headers)
    assert by_name.status_code == 200
    assert by_name.headers.get("X-Total-Count") == "2"

    by_ref = client.get(f"/api/orders?q={o2['reference']}", headers=admin_headers)
    assert by_ref.status_code == 200
    assert len(by_ref.json()) == 1

    wildcard = client.get("/api/orders?q=%", headers=admin_headers)
    assert wildcard.status_code == 200
    assert wildcard.json() == []
    assert wildcard.headers.get("X-Total-Count") == "0"

    # Filtres reception_mode et unpaid_only
    deliv_only = client.get("/api/orders?reception_mode=livraison", headers=admin_headers)
    assert deliv_only.status_code == 200
    assert deliv_only.headers.get("X-Total-Count") == "1"

    unpaid = client.get("/api/orders?unpaid_only=true", headers=admin_headers)
    assert unpaid.status_code == 200
    assert unpaid.headers.get("X-Total-Count") == "2"

    # Filtre date_from dans le futur -> 0 résultat
    future_iso = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    empty_date = client.get("/api/orders", headers=admin_headers, params={"date_from": future_iso})
    assert empty_date.status_code == 200
    assert empty_date.json() == []


def test_calendar_closures_past_dates_and_mutually_exclusive_options(client):
    """Rejette dates passées, jours/dates de fermeture atelier et options doublons de même type."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id, opt_ids = _seed_product(
        client,
        admin_headers,
        "calopt",
        options=[
            {"option_type": "taille", "name": "6 parts", "price_delta": "0.00"},
            {"option_type": "taille", "name": "12 parts", "price_delta": "4000.00"},
            {"option_type": "parfum", "name": "Chocolat", "price_delta": "1000.00"},
        ],
    )
    h_cust = _register_customer(client, "Mireille", "Cal", "+22997840001")
    cid = client.get("/api/auth/customer/me", headers=h_cust).json()["id"]

    # 1. Deux options de même type 'taille' -> 400
    dup_opt = client.post(
        "/api/orders/customer",
        headers=h_cust,
        json={"items": [{"product_id": prod_id, "quantity": 1, "option_ids": [opt_ids[0], opt_ids[1]]}]},
    )
    assert dup_opt.status_code == 400

    # Deux options de types distincts ('taille' + 'parfum') -> 201
    ok_opt = client.post(
        "/api/orders/customer",
        headers=h_cust,
        json={"items": [{"product_id": prod_id, "quantity": 1, "option_ids": [opt_ids[1], opt_ids[2]]}]},
    )
    assert ok_opt.status_code == 201

    # 2. Date dans le passé rejetée même en saisie atelier
    past_atelier = client.post(
        "/api/orders",
        headers=admin_headers,
        json={
            "customer_id": cid,
            "channel": "atelier",
            "requested_datetime": "2020-01-01T10:00:00Z",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert past_atelier.status_code == 400

    # 3. Fermeture configurée (date exceptionnelle + jour de semaine)
    closed_dt = datetime.now(timezone.utc) + timedelta(days=3)
    closed_weekday = (closed_dt + timedelta(days=1)).weekday()
    assert (
        client.patch(
            "/api/settings",
            headers=admin_headers,
            json={
                "closed_dates": closed_dt.date().isoformat(),
                "closed_weekdays": str(closed_weekday),
            },
        ).status_code
        == 200
    )

    # Commande sur date exceptionnelle fermée -> 400
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={"requested_datetime": closed_dt.isoformat(), "items": [{"product_id": prod_id, "quantity": 1}]},
        ).status_code
        == 400
    )

    # Commande sur jour de semaine fermé -> 400
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={
                "requested_datetime": (closed_dt + timedelta(days=1)).isoformat(),
                "items": [{"product_id": prod_id, "quantity": 1}],
            },
        ).status_code
        == 400
    )

    # Commande sur jour ouvert -> 201
    open_dt = closed_dt + timedelta(days=2)
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={"requested_datetime": open_dt.isoformat(), "items": [{"product_id": prod_id, "quantity": 1}]},
        ).status_code
        == 201
    )


def test_stock_movement_order_id_tracks_deduction_and_restock(client):
    """Relie déstockage et réintégration d'annulation via stock_movements.order_id."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id, _ = _seed_product(client, admin_headers, "stockoid")
    h_cust = _register_customer(client, "Yao", "Stock", "+22997850001")

    ing = client.post(
        "/api/recipes/ingredients",
        headers=admin_headers,
        json={
            "name": "Sucre StockOID",
            "unit": "kg",
            "unit_cost": "900.00",
            "current_stock": "10.000",
            "min_stock_alert": "1.000",
        },
    ).json()
    client.post(
        "/api/recipes",
        headers=admin_headers,
        json={"product_id": prod_id, "yield_quantity": 1, "items": [{"ingredient_id": ing["id"], "quantity": "2.000"}]},
    )

    order = client.post(
        "/api/orders/customer",
        headers=h_cust,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 2}]},
    ).json()
    oid = order["id"]

    assert client.patch(f"/api/orders/{oid}/status", headers=admin_headers, json={"status": "confirmee"}).status_code == 200
    assert (
        client.patch(
            f"/api/orders/{oid}/status",
            headers=admin_headers,
            json={"status": "en_preparation", "auto_deduct_stock": True},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/orders/{oid}/status",
            headers=admin_headers,
            json={"status": "annulee", "restock_on_cancel": True},
        ).status_code
        == 200
    )

    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        mvs = list(db.scalars(select(StockMovement).where(StockMovement.order_id == oid)).all())
        types = {mv.movement_type for mv in mvs}
        assert types == {StockMovementType.OUT, StockMovementType.ADJUSTMENT}
    finally:
        gen.close()


def test_optional_module_registry_guards_in_orders(client, monkeypatch):
    """Respecte module_registry.is_enabled pour promotions, parrainage, livraisons, tracking et stocks."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id, _ = _seed_product(client, admin_headers, "modguard")
    h_cust = _register_customer(client, "Ines", "Modules", "+22997860001")

    orig_is_enabled = module_registry.is_enabled
    disabled: set[str] = set()
    monkeypatch.setattr(module_registry, "is_enabled", lambda name: False if name in disabled else orig_is_enabled(name))

    # Promotions désactivées
    disabled.add("promotions")
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={"promotion_code": "ANY", "items": [{"product_id": prod_id, "quantity": 1}]},
        ).status_code
        == 400
    )
    disabled.clear()

    # Parrainage / portefeuille désactivé
    disabled.add("referrals")
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={"use_wallet_credit": True, "items": [{"product_id": prod_id, "quantity": 1}]},
        ).status_code
        == 400
    )
    disabled.clear()

    # Livraisons désactivées
    disabled.add("deliveries")
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={
                "reception_mode": "livraison",
                "items": [{"product_id": prod_id, "quantity": 1}],
                "delivery": {
                    "recipient_name": "Ines",
                    "recipient_phone": "+22997860001",
                    "address": "Cotonou Centre",
                },
            },
        ).status_code
        == 400
    )
    disabled.clear()

    # Tracking désactivé : la commande passe mais aucun événement comportemental n'est créé
    disabled.add("tracking")
    ok_no_track = client.post(
        "/api/orders/customer",
        headers=h_cust,
        json={"session_id": "sess-disabled-track", "items": [{"product_id": prod_id, "quantity": 1}]},
    )
    assert ok_no_track.status_code == 201
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        assert db.scalar(select(UserBehaviorEvent).where(UserBehaviorEvent.session_id == "sess-disabled-track")) is None
    finally:
        gen.close()
    disabled.clear()

    # Production/stocks désactivé : auto_deduct_stock rejeté (400)
    oid = ok_no_track.json()["id"]
    assert client.patch(f"/api/orders/{oid}/status", headers=admin_headers, json={"status": "confirmee"}).status_code == 200
    disabled.add("production_inventory")
    assert (
        client.patch(
            f"/api/orders/{oid}/status",
            headers=admin_headers,
            json={"status": "en_preparation", "auto_deduct_stock": True},
        ).status_code
        == 400
    )


def test_orders_router_filters_and_error_branches(client):
    """Couvre les filtres combinés, 404 client/staff/invité et validations d'adresse courte."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id, _ = _seed_product(client, admin_headers, "routererr")
    h_cust = _register_customer(client, "Rokia", "Router", "+22997870001")
    cid = client.get("/api/auth/customer/me", headers=h_cust).json()["id"]

    # Invité inconnu / mauvais jeton -> 404
    assert client.get("/api/orders/guest/CMD-INCONNU-001", params={"token": "jeton_invalide_12345"}).status_code == 404
    # Détail commande inconnue côté client et staff -> 404
    assert client.get("/api/orders/customer/mine/999999", headers=h_cust).status_code == 404
    assert client.get("/api/orders/999999", headers=admin_headers).status_code == 404

    # Création staff sans customer_id (400) et avec customer_id inexistant (404)
    assert (
        client.post(
            "/api/orders",
            headers=admin_headers,
            json={"items": [{"product_id": prod_id, "quantity": 1}]},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/orders",
            headers=admin_headers,
            json={"customer_id": 999999, "items": [{"product_id": prod_id, "quantity": 1}]},
        ).status_code
        == 404
    )

    # Adresse contenant moins de 3 caractères utiles après strip -> 422
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={
                "reception_mode": "livraison",
                "items": [{"product_id": prod_id, "quantity": 1}],
                "delivery": {
                    "recipient_name": "Rokia",
                    "recipient_phone": "+22997870001",
                    "address": " a ",
                },
            },
        ).status_code
        == 422
    )

    # Création puis filtrage combiné (status, channel, customer_id, date_to)
    created = client.post(
        "/api/orders/customer",
        headers=h_cust,
        json={"items": [{"product_id": prod_id, "quantity": 1, "custom_message": None}]},
    )
    assert created.status_code == 201
    future_iso = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    filtered = client.get(
        "/api/orders",
        headers=admin_headers,
        params={"status": "nouvelle", "channel": "web", "customer_id": cid, "date_to": future_iso},
    )
    assert filtered.status_code == 200
    assert len(filtered.json()) == 1


def test_order_promotions_wallet_min_delay_and_quote_edge_cases(client):
    """Couvre les règles promotionnelles, portefeuille, délai préparation, invité email doublon et devis."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod1_id, _ = _seed_product(client, admin_headers, "edge1")
    prod2_id, _ = _seed_product(client, admin_headers, "edge2")
    h_cust = _register_customer(client, "Benoit", "Edge", "+22997880001")
    cid = client.get("/api/auth/customer/me", headers=h_cust).json()["id"]

    # Livraison sans bloc delivery (400), sur mesure sans nom (400), option invalide (400)
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={"reception_mode": "livraison", "items": [{"product_id": prod1_id, "quantity": 1}]},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={"items": [{"product_id": None, "custom_product_name": "  ", "quantity": 1}]},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={"items": [{"product_id": prod1_id, "quantity": 1, "option_ids": [999999]}]},
        ).status_code
        == 400
    )

    # Délai minimum de préparation non respecté (min_order_hours=24)
    assert client.patch("/api/settings", headers=admin_headers, json={"min_order_hours": 24}).status_code == 200
    too_soon = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={"requested_datetime": too_soon, "items": [{"product_id": prod1_id, "quantity": 1}]},
        ).status_code
        == 400
    )
    assert client.patch("/api/settings", headers=admin_headers, json={"min_order_hours": 0}).status_code == 200

    # Promotions : inexistante, épuisée, montant minimum, ciblée mauvais produit, lien valide, globale % et fixe
    now = datetime.now(timezone.utc)
    p_max = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Max1",
            "code": "ONCE1",
            "discount_type": "fixed",
            "discount_value": "500.00",
            "max_uses": 1,
            "start_date": (now - timedelta(days=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    ).json()
    p_min = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Min50k",
            "code": "MIN50K",
            "discount_type": "fixed",
            "discount_value": "1000.00",
            "min_order_amount": "50000.00",
            "start_date": (now - timedelta(days=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    ).json()
    client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "OnlyProd2",
            "code": "ONLYP2",
            "discount_type": "fixed",
            "discount_value": "1000.00",
            "product_ids": [prod2_id],
            "start_date": (now - timedelta(days=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    )
    p_pct = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Global10Pct",
            "code": "GLOB10",
            "share_token": "lien-glob-10",
            "discount_type": "percentage",
            "discount_value": "10.00",
            "start_date": (now - timedelta(days=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    ).json()
    assert p_max["code"] == "ONCE1" and p_min["code"] == "MIN50K" and p_pct["share_token"] == "lien-glob-10"

    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={"promotion_code": "INEXISTANT", "items": [{"product_id": prod1_id, "quantity": 1}]},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={"promotion_code": "MIN50K", "items": [{"product_id": prod1_id, "quantity": 1}]},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={"promotion_code": "ONLYP2", "items": [{"product_id": prod1_id, "quantity": 1}]},
        ).status_code
        == 400
    )

    # Utilisation unique de ONCE1 puis 2e tentative rejetée (400), + devis avec promo fixe
    o_fixed = client.post(
        "/api/orders/customer",
        headers=h_cust,
        json={
            "promotion_code": "ONCE1",
            "items": [
                {"product_id": prod1_id, "quantity": 1},
                {"product_id": None, "custom_product_name": "Box Sur Mesure", "quantity": 1},
            ],
        },
    )
    assert o_fixed.status_code == 201
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={"promotion_code": "ONCE1", "items": [{"product_id": prod1_id, "quantity": 1}]},
        ).status_code
        == 400
    )
    custom_fixed_id = next(i["id"] for i in o_fixed.json()["items"] if i["product_id"] is None)
    assert (
        client.patch(
            f"/api/orders/{o_fixed.json()['id']}/quote",
            headers=admin_headers,
            json={"items": [{"order_item_id": custom_fixed_id, "unit_price": "2000.00", "options_summary": None}]},
        ).status_code
        == 200
    )

    # Lien promo en pourcentage + portefeuille + session tracking + devis avec recalcul %
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        cust = db.get(Customer, cid)
        assert cust is not None
        cust.wallet_balance = Decimal("3000.00")
        cust.email = "dup.guest@example.com"
        db.commit()
    finally:
        gen.close()

    client.post(
        "/api/tracking/events",
        json={"session_id": "sess-wallet-link", "event_type": "page_view", "page_path": "/"},
    )
    o_pct = client.post(
        "/api/orders/customer",
        headers=h_cust,
        json={
            "promotion_link_token": "lien-glob-10",
            "use_wallet_credit": True,
            "session_id": "sess-wallet-link",
            "items": [
                {"product_id": prod1_id, "quantity": 1},
                {"product_id": None, "custom_product_name": "Gâteau Devis %", "quantity": 1},
            ],
        },
    )
    assert o_pct.status_code == 201
    assert Decimal(o_pct.json()["wallet_credit_used"]) == Decimal("3000.00")

    custom_pct_id = next(i["id"] for i in o_pct.json()["items"] if i["product_id"] is None)
    # Cas d'erreurs devis : commande inconnue (404), ligne dupliquée (400), ligne inconnue (404)
    assert (
        client.patch(
            "/api/orders/999999/quote",
            headers=admin_headers,
            json={"items": [{"order_item_id": custom_pct_id, "unit_price": "1000.00"}]},
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/orders/{o_pct.json()['id']}/quote",
            headers=admin_headers,
            json={
                "items": [
                    {"order_item_id": custom_pct_id, "unit_price": "1000.00"},
                    {"order_item_id": custom_pct_id, "unit_price": "2000.00"},
                ]
            },
        ).status_code
        == 400
    )
    assert (
        client.patch(
            f"/api/orders/{o_pct.json()['id']}/quote",
            headers=admin_headers,
            json={"items": [{"order_item_id": 999999, "unit_price": "1000.00"}]},
        ).status_code
        == 404
    )
    q_pct = client.patch(
        f"/api/orders/{o_pct.json()['id']}/quote",
        headers=admin_headers,
        json={"items": [{"order_item_id": custom_pct_id, "unit_price": "2000.00"}]},
    )
    assert q_pct.status_code == 200
    # 8000 + 2000 = 10000 ; remise 10 % = 1000 ; total = 9000 ; wallet 3000 -> balance_due = 6000
    assert Decimal(q_pct.json()["discount_amount"]) == Decimal("1000.00")
    assert Decimal(q_pct.json()["balance_due"]) == Decimal("6000.00")

    # Commande invité avec e-mail déjà utilisé par un autre client : création acceptée sans conflit email
    g_dup_email = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Invité",
            "guest_last_name": "EmailDup",
            "guest_phone": "+22997880099",
            "guest_email": "dup.guest@example.com",
            "items": [{"product_id": prod1_id, "quantity": 1}],
        },
    )
    assert g_dup_email.status_code == 201


def test_order_status_edge_cases_and_pending_payment_cancellation(client):
    """Couvre 404, idempotence, transition interdite, paiement pending annulé et déstockage sans recette."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id, _ = _seed_product(client, admin_headers, "stedge")
    h_cust = _register_customer(client, "Lina", "Status", "+22997890001")

    # Dates de fermeture malformées tolérées sans planter le parsing
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        cfg = db.get(ShopSettings, 1)
        if cfg is not None:
            cfg.closed_dates = " ,pas-une-date,2099-12-31"
            db.commit()
    finally:
        gen.close()

    order = client.post(
        "/api/orders/customer",
        headers=h_cust,
        json={
            "requested_datetime": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
            "items": [
                {"product_id": prod_id, "quantity": 1},
                {"product_id": None, "custom_product_name": "Décoration", "quantity": 1},
            ],
        },
    ).json()
    oid = order["id"]

    # Commande inconnue (404), idempotence nouvelle -> nouvelle (200), transition interdite nouvelle -> prete (400)
    assert client.patch("/api/orders/999999/status", headers=admin_headers, json={"status": "confirmee"}).status_code == 404
    assert client.patch(f"/api/orders/{oid}/status", headers=admin_headers, json={"status": "nouvelle"}).status_code == 200
    assert client.patch(f"/api/orders/{oid}/status", headers=admin_headers, json={"status": "prete"}).status_code == 400

    # Paiement en attente (PENDING) annulé automatiquement lors de l'annulation commande
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        db.add(
            Payment(
                reference="PAY-PEND-CANCEL",
                order_id=oid,
                amount=Decimal("4000.00"),
                method=PaymentMethod.MOBILE_MONEY,
                status=PaymentStatus.PENDING,
            )
        )
        db.commit()
    finally:
        gen.close()

    assert client.patch(f"/api/orders/{oid}/status", headers=admin_headers, json={"status": "confirmee"}).status_code == 200
    assert (
        client.patch(
            f"/api/orders/{oid}/status",
            headers=admin_headers,
            json={"status": "en_preparation", "auto_deduct_stock": True},
        ).status_code
        == 200
    )
    cancelled = client.patch(
        f"/api/orders/{oid}/status",
        headers=admin_headers,
        json={"status": "annulee", "restock_on_cancel": True},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["payments"][0]["status"] == "annule"


def test_quote_overpayment_guard_paid_self_cancel_guard_and_schema_ceilings(client):
    """Protège contre un devis inférieur au montant payé, l'annulation client payée et les débordements."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id, _ = _seed_product(client, admin_headers, "guards")
    h_cust = _register_customer(client, "Salim", "Guards", "+22997920001")

    # 1. Devis inférieur au montant déjà encaissé -> refusé (400) sans corrompre la commande
    o_custom = client.post(
        "/api/orders/customer",
        headers=h_cust,
        json={"items": [{"product_id": None, "custom_product_name": "Pièce montée", "quantity": 1}]},
    ).json()
    item_id = o_custom["items"][0]["id"]
    assert (
        client.patch(
            f"/api/orders/{o_custom['id']}/quote",
            headers=admin_headers,
            json={"items": [{"order_item_id": item_id, "unit_price": "30000.00"}]},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/payments",
            headers=admin_headers,
            json={"order_id": o_custom["id"], "amount": "25000.00", "method": "mobile_money"},
        ).status_code
        == 201
    )
    low_quote = client.patch(
        f"/api/orders/{o_custom['id']}/quote",
        headers=admin_headers,
        json={"items": [{"order_item_id": item_id, "unit_price": "10000.00"}]},
    )
    assert low_quote.status_code == 400
    still_intact = client.get(f"/api/orders/{o_custom['id']}", headers=admin_headers).json()
    assert Decimal(still_intact["total_amount"]) == Decimal("30000.00")
    assert Decimal(still_intact["balance_due"]) == Decimal("5000.00")

    # 2. Annulation autonome client refusée sur commande déjà payée -> 400
    assert client.post(f"/api/orders/customer/mine/{o_custom['id']}/cancel", headers=h_cust).status_code == 400

    # 3. Plafonds de validation sur fee et option_ids
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={
                "reception_mode": "livraison",
                "items": [{"product_id": prod_id, "quantity": 1}],
                "delivery": {
                    "recipient_name": "Salim",
                    "recipient_phone": "+22997920001",
                    "address": "Cotonou Centre",
                    "fee": "999999999.00",
                },
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/orders/customer",
            headers=h_cust,
            json={"items": [{"product_id": prod_id, "quantity": 1, "option_ids": [1] * 21}]},
        ).status_code
        == 422
    )



