"""Tests complets du suivi comportemental utilisateur, de la commande invité et des liens promo.

Couvre la collecte unitaire et par lot des interactions (vues, temps passé,
clics, recherches, entonnoir), le rattachement de session anonyme à un client,
les tableaux de bord comportementaux, la résolution/validation des liens de
promotion et coupons, le parcours complet de commande sans compte et le suivi
invité sécurisé par jeton.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.core.config import settings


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


def _seed_catalog(client, admin_headers: dict[str, str]) -> tuple[int, int, int]:
    cat_resp = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": "Pâtisseries Fines", "slug": "patisseries-fines-track"},
    )
    assert cat_resp.status_code == 201
    cat_id = cat_resp.json()["id"]

    p1 = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat_id,
            "name": "Fraisier Royal",
            "slug": "fraisier-royal-track",
            "base_price": "15000",
            "min_prep_hours": 0,
        },
    )
    p2 = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat_id,
            "name": "Éclair Chocolat",
            "slug": "eclair-chocolat-track",
            "base_price": "3000",
            "min_prep_hours": 0,
        },
    )
    assert p1.status_code == 201 and p2.status_code == 201
    return cat_id, p1.json()["id"], p2.json()["id"]


def test_behavior_tracking_events_batch_link_and_analytics(client):
    """Vérifie la collecte comportementale, le rattachement session et les analyses d'engagement."""
    admin_headers = _admin_headers(client)
    cat_id, prod1_id, prod2_id = _seed_catalog(client, admin_headers)

    # 1. Événement unitaire anonyme : consultation produit avec temps passé important
    ev1 = client.post(
        "/api/tracking/events",
        json={
            "session_id": "anon-sess-001",
            "event_type": "product_view",
            "page_path": f"/products/{prod1_id}",
            "product_id": prod1_id,
            "category_id": cat_id,
            "duration_ms": 45000,
            "scroll_depth_pct": 90,
        },
    )
    assert ev1.status_code == 201
    assert ev1.json()["customer_id"] is None
    assert ev1.json()["duration_ms"] == 45000

    # 2. Envoi par lot d'interactions (temps prolongé, clics, recherche, ajout panier, checkout)
    batch = client.post(
        "/api/tracking/events/batch",
        json={
            "events": [
                {
                    "session_id": "anon-sess-001",
                    "event_type": "product_dwell",
                    "product_id": prod1_id,
                    "duration_ms": 30000,
                    "scroll_depth_pct": 100,
                },
                {
                    "session_id": "anon-sess-001",
                    "event_type": "click",
                    "element_id": "btn_order_now",
                    "page_path": f"/products/{prod1_id}",
                },
                {
                    "session_id": "anon-sess-001",
                    "event_type": "search",
                    "search_query": "fraisier anniversaire",
                    "page_path": "/catalog",
                },
                {
                    "session_id": "anon-sess-001",
                    "event_type": "add_to_cart",
                    "product_id": prod1_id,
                },
                {
                    "session_id": "anon-sess-001",
                    "event_type": "checkout_start",
                    "page_path": "/checkout",
                },
                {
                    "session_id": "anon-sess-002",
                    "event_type": "product_view",
                    "product_id": prod2_id,
                    "duration_ms": 5000,
                },
            ]
        },
    )
    assert batch.status_code == 201
    assert batch.json()["recorded_count"] == 6

    # 3. Le visiteur anonyme crée un compte et rattache sa session
    reg = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Nadia",
            "last_name": "Bello",
            "phone": "+22997445566",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    me = client.get("/api/auth/customer/me", headers=cust_headers)
    customer_id = me.json()["id"]

    link_resp = client.post(
        "/api/tracking/link-session",
        headers=cust_headers,
        json={"session_id": "anon-sess-001"},
    )
    assert link_resp.status_code == 200
    assert link_resp.json()["linked_events_count"] == 6

    # 4. Vérification du tableau de bord comportemental global
    summary_resp = client.get("/api/tracking/analytics/summary?days=30", headers=admin_headers)
    assert summary_resp.status_code == 200
    summary = summary_resp.json()
    assert summary["total_events"] == 7
    assert summary["unique_sessions"] == 2
    assert summary["identified_customers"] == 1
    assert summary["top_engaged_products"][0]["product_id"] == prod1_id
    assert summary["top_engaged_products"][0]["total_duration_ms"] == 75000
    assert summary["top_clicked_elements"][0]["element_id"] == "btn_order_now"
    assert summary["top_searches"][0]["query"] == "fraisier anniversaire"
    assert summary["conversion_funnel"]["product_view_sessions"] == 2
    assert summary["conversion_funnel"]["add_to_cart_sessions"] == 1
    assert summary["conversion_funnel"]["checkout_start_sessions"] == 1

    # 5. Profil comportemental individuel du client
    prof_resp = client.get(f"/api/tracking/analytics/customers/{customer_id}", headers=admin_headers)
    assert prof_resp.status_code == 200
    profile = prof_resp.json()
    assert profile["total_events"] == 6
    assert profile["product_interests"][0]["product_id"] == prod1_id
    assert profile["product_interests"][0]["total_duration_ms"] == 75000
    assert "fraisier anniversaire" in profile["recent_searches"]
    assert "btn_order_now" in profile["recent_clicks"]

    # 6. Isolation RBAC : un livreur ne peut pas lire les analyses comportementales
    courier_user = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Livreur Test",
            "email": "livreur.track@bakery.com",
            "password": "Password123!",
            "role_codes": ["livreur"],
        },
    )
    assert courier_user.status_code == 201
    courier_login = client.post(
        "/api/auth/staff/login",
        json={"email": "livreur.track@bakery.com", "password": "Password123!"},
    )
    courier_headers = {"Authorization": f"Bearer {courier_login.json()['access_token']}"}
    assert client.get("/api/tracking/analytics/summary", headers=courier_headers).status_code == 403


def test_guest_checkout_with_coupon_and_promo_link(client):
    """Vérifie la commande sans compte avec lien de promotion, coupon, suivi invité et rapprochement."""
    admin_headers = _admin_headers(client)
    _, prod1_id, prod2_id = _seed_catalog(client, admin_headers)

    now = datetime.now(timezone.utc)
    promo_link_resp = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Offre Lien VIP",
            "share_token": "offre-vip-2000",
            "discount_type": "fixed",
            "discount_value": "2000",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    )
    assert promo_link_resp.status_code == 201
    assert promo_link_resp.json()["share_token"] == "offre-vip-2000"

    promo_coupon_resp = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Coupon Bienvenue 10%",
            "code": "BIENVENUE10",
            "discount_type": "percentage",
            "discount_value": "10",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    )
    assert promo_coupon_resp.status_code == 201
    assert promo_coupon_resp.json()["share_token"] is not None

    # 1. Résolution publique du lien de promotion avec suivi comportemental
    resolved = client.get("/api/promotions/link/offre-vip-2000?session_id=guest-sess-99")
    assert resolved.status_code == 200
    assert resolved.json()["share_path"] == "/promo/offre-vip-2000"

    # 2. Validation publique du lien promo sur un panier avant commande
    val_resp = client.post(
        "/api/promotions/validate",
        json={
            "promotion_link_token": "offre-vip-2000",
            "items": [{"product_id": prod1_id, "quantity": 1}],
        },
    )
    assert val_resp.status_code == 200
    assert Decimal(val_resp.json()["discount_amount"]) == Decimal("2000.00")
    assert Decimal(val_resp.json()["total_after_discount"]) == Decimal("13000.00")

    # 3. Commande invité SANS compte avec lien de promotion et livraison
    guest_order_resp = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Koffi",
            "guest_last_name": "Mensah",
            "guest_phone": "+229 97 88 99 00",
            "guest_email": "koffi.guest@example.com",
            "reception_mode": "livraison",
            "promotion_link_token": "offre-vip-2000",
            "session_id": "guest-sess-99",
            "delivery": {
                "recipient_name": "Koffi Mensah",
                "recipient_phone": "+22997889900",
                "address": "Cotonou Haie Vive",
                "fee": "1000",
            },
            "items": [{"product_id": prod1_id, "quantity": 1}],
        },
    )
    assert guest_order_resp.status_code == 201
    order1 = guest_order_resp.json()
    assert order1["is_guest_order"] is True
    assert order1["guest_access_token"] is not None
    assert Decimal(order1["discount_amount"]) == Decimal("2000.00")
    assert Decimal(order1["total_amount"]) == Decimal("14000.00")
    assert order1["delivery"]["delivery_pin"] is not None

    guest_token = order1["guest_access_token"]
    ref1 = order1["reference"]

    # 4. Consultation sécurisée de la commande invité et suivi GPS livraison
    lookup_ok = client.get(f"/api/orders/guest/{ref1}?token={guest_token}")
    assert lookup_ok.status_code == 200
    assert lookup_ok.json()["reference"] == ref1

    lookup_bad = client.get(f"/api/orders/guest/{ref1}?token=mauvais_jeton_invalide_123")
    assert lookup_bad.status_code == 404

    track_ok = client.get(f"/api/deliveries/order/{order1['id']}/tracking?guest_token={guest_token}")
    assert track_ok.status_code == 200
    assert track_ok.json()["order_id"] == order1["id"]

    track_bad = client.get(f"/api/deliveries/order/{order1['id']}/tracking?guest_token=faux_jeton")
    assert track_bad.status_code == 403

    # 5. Deuxième commande invité avec le même téléphone et un code coupon
    guest_order2_resp = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Koffi",
            "guest_last_name": "Mensah",
            "guest_phone": "+22997889900",
            "reception_mode": "retrait",
            "promotion_code": "BIENVENUE10",
            "items": [{"product_id": prod2_id, "quantity": 2}],
        },
    )
    assert guest_order2_resp.status_code == 201
    order2 = guest_order2_resp.json()
    assert order2["customer_id"] == order1["customer_id"]
    assert Decimal(order2["discount_amount"]) == Decimal("600.00")
    assert Decimal(order2["total_amount"]) == Decimal("5400.00")

    # 6. Si l'invité crée plus tard un compte avec ce numéro, il doit d'abord vérifier le numéro par OTP
    claim_req = client.post("/api/auth/customer/claim/request", json={"phone": "+22997889900"})
    assert claim_req.status_code == 200
    claim_body = claim_req.json()
    reg_later = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Koffi",
            "last_name": "Mensah",
            "phone": "+22997889900",
            "password": "Password123!",
            "claim_token": claim_body["claim_token"],
            "claim_otp": claim_body["debug_otp"],
        },
    )
    assert reg_later.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg_later.json()['access_token']}"}
    my_orders = client.get("/api/orders/customer/mine", headers=cust_headers)
    assert my_orders.status_code == 200
    assert len(my_orders.json()) == 2


def test_guest_checkout_and_promo_link_error_cases(client):
    """Vérifie le rejet propre des liens expirés, coupons invalides et livraisons incomplètes."""
    admin_headers = _admin_headers(client)
    _, prod1_id, prod2_id = _seed_catalog(client, admin_headers)

    now = datetime.now(timezone.utc)
    expired_promo = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Promo Expirée",
            "share_token": "promo-expiree",
            "discount_type": "fixed",
            "discount_value": "1000",
            "start_date": (now - timedelta(days=10)).isoformat(),
            "end_date": (now - timedelta(days=1)).isoformat(),
        },
    )
    assert expired_promo.status_code == 201

    targeted_promo = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Promo Ciblée Produit 1",
            "code": "ONLYP1",
            "discount_type": "fixed",
            "discount_value": "1500",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=2)).isoformat(),
            "product_ids": [prod1_id],
        },
    )
    assert targeted_promo.status_code == 201

    assert client.get("/api/promotions/link/inexistant").status_code == 404
    assert client.get("/api/promotions/link/promo-expiree").status_code == 400

    # Validation sur mauvais produit ciblé
    bad_target = client.post(
        "/api/promotions/validate",
        json={
            "promotion_code": "ONLYP1",
            "items": [{"product_id": prod2_id, "quantity": 1}],
        },
    )
    assert bad_target.status_code == 400

    # Commande invité avec coupon inexistant
    bad_coupon = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Ali",
            "guest_last_name": "Sabi",
            "guest_phone": "+22997009988",
            "reception_mode": "retrait",
            "promotion_code": "FAUXCODE",
            "items": [{"product_id": prod1_id, "quantity": 1}],
        },
    )
    assert bad_coupon.status_code == 400

    # Commande invité en livraison sans bloc delivery
    missing_delivery = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Ali",
            "guest_last_name": "Sabi",
            "guest_phone": "+22997009988",
            "reception_mode": "livraison",
            "items": [{"product_id": prod1_id, "quantity": 1}],
        },
    )
    assert missing_delivery.status_code == 400

