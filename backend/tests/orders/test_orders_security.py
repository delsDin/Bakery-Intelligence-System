"""Tests de sécurité et de confidentialité du module commandes.

Couvre la séparation des schémas de sortie (non-exposition du coût interne de
fabrication, des erreurs brutes fournisseur, du jeton invité en lecture et du code
PIN hors rôles autorisés), le verrouillage serveur des frais de livraison, la
validation des URLs d'image de référence, le contrôle X-Forwarded-For du
rate-limit invité, ainsi que le blocage des comptes clients enregistrés ou
désactivés et des catégories inactives.
"""

from decimal import Decimal
from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import guest_order_rate_limiter
from app.models import (
    BehaviorEventType,
    Category,
    Delivery,
    Payment,
    PaymentMethod,
    PaymentStatus,
    UserBehaviorEvent,
)


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _seed_product_with_cost(client, admin_headers: dict[str, str], suffix: str) -> tuple[int, int]:
    cat_resp = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": f"Cat Sec {suffix}", "slug": f"cat-sec-{suffix}"},
    )
    assert cat_resp.status_code == 201
    cat_id = cat_resp.json()["id"]

    prod_resp = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat_id,
            "name": f"Fraisier Sec {suffix}",
            "slug": f"fraisier-sec-{suffix}",
            "base_price": "10000.00",
            "packaging_cost": "500.00",
            "min_prep_hours": 0,
        },
    )
    assert prod_resp.status_code == 201
    prod_id = prod_resp.json()["id"]

    ing_resp = client.post(
        "/api/recipes/ingredients",
        headers=admin_headers,
        json={
            "name": f"Beurre Sec {suffix}",
            "unit": "kg",
            "unit_cost": "4000.00",
            "current_stock": "50.000",
            "min_stock_alert": "2.000",
        },
    )
    assert ing_resp.status_code == 201
    rec_resp = client.post(
        "/api/recipes",
        headers=admin_headers,
        json={
            "product_id": prod_id,
            "yield_quantity": 2,
            "items": [{"ingredient_id": ing_resp.json()["id"], "quantity": "1.000"}],
        },
    )
    assert rec_resp.status_code == 201
    return cat_id, prod_id


def _db_session(client):
    gen = client.app.dependency_overrides[get_db]()
    return gen, next(gen)


def test_public_order_routes_hide_internal_cost_provider_error_and_guest_token(client):
    """Vérifie la non-exposition des champs internes sur les routes client, invité et production."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    _, prod_id = _seed_product_with_cost(client, admin_headers, "leak")

    baker_resp = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Boulanger Atelier",
            "email": "baker.sec@bakery.com",
            "password": "Password123!",
            "role_codes": ["production"],
        },
    )
    assert baker_resp.status_code == 201
    baker_headers = _login_staff(client, "baker.sec@bakery.com", "Password123!")

    reg = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Amina",
            "last_name": "Kora",
            "phone": "+22997610001",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    c_order = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Amina Kora",
                "recipient_phone": "+22997610001",
                "address": "Cotonou Centre",
                "fee": "1000.00",
            },
        },
    )
    assert c_order.status_code == 201
    c_data = c_order.json()
    assert "unit_cost_snapshot" not in c_data["items"][0]
    assert c_data["delivery"]["delivery_pin"] is not None

    gen, db = _db_session(client)
    try:
        db.add(
            Payment(
                reference="PAY-SEC-ERR",
                order_id=c_data["id"],
                amount=Decimal("5000.00"),
                method=PaymentMethod.MOBILE_MONEY,
                status=PaymentStatus.PENDING,
                provider_name="fedapay",
                provider_error="HTTP 502 secret upstream trace",
            )
        )
        db.commit()
    finally:
        gen.close()

    mine_list = client.get("/api/orders/customer/mine", headers=cust_headers).json()
    assert "unit_cost_snapshot" not in mine_list[0]["items"][0]
    assert "provider_error" not in mine_list[0]["payments"][0]

    mine_detail = client.get(f"/api/orders/customer/mine/{c_data['id']}", headers=cust_headers).json()
    assert "unit_cost_snapshot" not in mine_detail["items"][0]
    assert "provider_error" not in mine_detail["payments"][0]

    g_order = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Koffi",
            "guest_last_name": "Guest",
            "guest_phone": "+22997610002",
            "reception_mode": "retrait",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert g_order.status_code == 201
    g_data = g_order.json()
    assert "unit_cost_snapshot" not in g_data["items"][0]
    assert g_data["guest_access_token"] is not None

    g_lookup = client.get(
        f"/api/orders/guest/{g_data['reference']}",
        params={"token": g_data["guest_access_token"]},
    )
    assert g_lookup.status_code == 200
    g_read = g_lookup.json()
    assert "guest_access_token" not in g_read
    assert "unit_cost_snapshot" not in g_read["items"][0]

    admin_detail = client.get(f"/api/orders/{c_data['id']}", headers=admin_headers).json()
    assert Decimal(admin_detail["items"][0]["unit_cost_snapshot"]) == Decimal("2500.00")
    assert admin_detail["delivery"]["delivery_pin"] == c_data["delivery"]["delivery_pin"]
    assert admin_detail["payments"][0]["provider_error"] == "HTTP 502 secret upstream trace"

    baker_detail = client.get(f"/api/orders/{c_data['id']}", headers=baker_headers).json()
    assert Decimal(baker_detail["items"][0]["unit_cost_snapshot"]) == Decimal("2500.00")
    assert baker_detail["delivery"]["delivery_pin"] is None

    baker_list = client.get("/api/orders", headers=baker_headers).json()
    target_in_list = next(o for o in baker_list if o["id"] == c_data["id"])
    assert target_in_list["delivery"]["delivery_pin"] is None

    gen, db = _db_session(client)
    try:
        db_deliv = db.scalar(select(Delivery).where(Delivery.order_id == c_data["id"]))
        assert db_deliv is not None
        assert db_deliv.delivery_pin == c_data["delivery"]["delivery_pin"]
    finally:
        gen.close()


def test_delivery_zone_required_and_fee_locked_when_zones_configured(client):
    """Empêche le contournement des frais de livraison dès que des zones actives existent."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    _, prod_id = _seed_product_with_cost(client, admin_headers, "zone")

    zone_resp = client.post(
        "/api/deliveries/zones",
        headers=admin_headers,
        json={"name": "Cotonou Centre Zone", "fee": "2000.00", "estimated_minutes": 30},
    )
    assert zone_resp.status_code == 201
    zone_id = zone_resp.json()["id"]

    reg = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Saliou",
            "last_name": "Zone",
            "phone": "+22997620001",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    cust_id = client.get("/api/auth/customer/me", headers=cust_headers).json()["id"]

    bypass_cust = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Saliou",
                "recipient_phone": "+22997620001",
                "address": "Cotonou",
                "fee": "0.00",
            },
        },
    )
    assert bypass_cust.status_code == 400

    bypass_guest = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Invité",
            "guest_last_name": "Zone",
            "guest_phone": "+22997620002",
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Invité",
                "recipient_phone": "+22997620002",
                "address": "Cotonou",
                "fee": "0.00",
            },
        },
    )
    assert bypass_guest.status_code == 400

    ok_cust = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Saliou",
                "recipient_phone": "+22997620001",
                "address": "Cotonou",
                "zone_id": zone_id,
                "fee": "0.00",
            },
        },
    )
    assert ok_cust.status_code == 201
    assert Decimal(ok_cust.json()["delivery_fee"]) == Decimal("2000.00")

    staff_custom_fee = client.post(
        "/api/orders",
        headers=admin_headers,
        json={
            "customer_id": cust_id,
            "channel": "atelier",
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Saliou",
                "recipient_phone": "+22997620001",
                "address": "Hors zone Porto-Novo",
                "zone": "Hors zone",
                "fee": "3500.00",
            },
        },
    )
    assert staff_custom_fee.status_code == 201
    assert Decimal(staff_custom_fee.json()["delivery_fee"]) == Decimal("3500.00")


def test_order_reference_image_url_validation(client):
    """Rejette les schémas dangereux sur reference_image_url et accepte médias sûrs et privés."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    _seed_product_with_cost(client, admin_headers, "img")

    reg = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Nadia",
            "last_name": "Img",
            "phone": "+22997630001",
            "password": "Password123!",
        },
    )
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    for bad_url in (
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "file:///etc/passwd",
        "/media/../etc/passwd",
        "/api/media/private/../secret.webp",
    ):
        resp = client.post(
            "/api/orders/customer",
            headers=cust_headers,
            json={
                "items": [
                    {
                        "product_id": None,
                        "custom_product_name": "Gâteau test",
                        "quantity": 1,
                        "reference_image_url": bad_url,
                    }
                ]
            },
        )
        assert resp.status_code == 422, f"URL dangereuse acceptée : {bad_url}"

    for good_url in (
        "/media/custom/modele.webp",
        "/api/media/private/custom_orders/1/modele.webp",
        "https://cdn.example.com/cakes/heart.webp",
    ):
        resp = client.post(
            "/api/orders/customer",
            headers=cust_headers,
            json={
                "items": [
                    {
                        "product_id": None,
                        "custom_product_name": "Gâteau cœur",
                        "quantity": 1,
                        "reference_image_url": good_url,
                    }
                ]
            },
        )
        assert resp.status_code == 201
        assert resp.json()["items"][0]["reference_image_url"] == good_url


def test_guest_rate_limit_ignores_untrusted_x_forwarded_for(client, monkeypatch):
    """Vérifie qu'un client non-proxy ne peut pas contourner le rate-limit en falsifiant X-Forwarded-For."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    _, prod_id = _seed_product_with_cost(client, admin_headers, "rl")

    monkeypatch.setattr(settings, "TRUSTED_PROXY_HOSTS", "127.0.0.1,::1")
    guest_order_rate_limiter.reset()
    try:
        payload = {
            "guest_first_name": "Visiteur",
            "guest_last_name": "Rate",
            "guest_phone": "+22997640001",
            "items": [{"product_id": prod_id, "quantity": 1}],
        }
        for _ in range(20):
            r = client.post("/api/orders/guest", json=payload)
            assert r.status_code == 201

        assert client.post("/api/orders/guest", json=payload).status_code == 429
        spoofed = client.post(
            "/api/orders/guest",
            headers={"X-Forwarded-For": "203.0.113.77"},
            json=payload,
        )
        assert spoofed.status_code == 429
    finally:
        guest_order_rate_limiter.reset()


def test_guest_order_blocks_registered_accounts_and_protects_session_tracking(client):
    """Bloque la commande invité sur un compte protégé par mot de passe et isole le tracking session."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    _, prod_id = _seed_product_with_cost(client, admin_headers, "guestprot")

    reg = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Victime",
            "last_name": "Inscrite",
            "phone": "+22997650001",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201
    victim_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    client.post(
        "/api/tracking/events",
        json={"session_id": "attacker-sess-sec", "event_type": "page_view", "page_path": "/"},
    )

    hijack = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Tiers",
            "guest_last_name": "Malveillant",
            "guest_phone": "+22997650001",
            "session_id": "attacker-sess-sec",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert hijack.status_code == 409
    assert client.get("/api/orders/customer/mine", headers=victim_headers).json() == []

    gen, db = _db_session(client)
    try:
        ev = db.scalar(select(UserBehaviorEvent).where(UserBehaviorEvent.session_id == "attacker-sess-sec"))
        assert ev is not None and ev.customer_id is None
    finally:
        gen.close()

    crm_cust = client.post(
        "/api/customers",
        headers=admin_headers,
        json={"first_name": "Sans", "last_name": "Compte", "phone": "+22997650002"},
    )
    assert crm_cust.status_code == 201
    client.post(
        "/api/tracking/events",
        json={"session_id": "other-anon-sess", "event_type": "page_view", "page_path": "/catalog"},
    )
    g2 = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Sans",
            "guest_last_name": "Compte",
            "guest_phone": "+22997650002",
            "session_id": "other-anon-sess",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert g2.status_code == 201
    gen, db = _db_session(client)
    try:
        ev2 = db.scalar(
            select(UserBehaviorEvent).where(
                UserBehaviorEvent.session_id == "other-anon-sess",
                UserBehaviorEvent.event_type == BehaviorEventType.PAGE_VIEW,
            )
        )
        assert ev2 is not None and ev2.customer_id is None
    finally:
        gen.close()


def test_inactive_customer_and_inactive_category_blocked_on_order(client):
    """Bloque toute commande sur un client désactivé ou un produit de catégorie inactive."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    cat_id, prod_id = _seed_product_with_cost(client, admin_headers, "inact")

    c_resp = client.post(
        "/api/customers",
        headers=admin_headers,
        json={"first_name": "Client", "last_name": "Desactive", "phone": "+22997660001"},
    )
    assert c_resp.status_code == 201
    inactive_cid = c_resp.json()["id"]
    assert (
        client.patch(f"/api/customers/{inactive_cid}", headers=admin_headers, json={"is_active": False}).status_code
        == 200
    )

    r_staff_inact = client.post(
        "/api/orders",
        headers=admin_headers,
        json={"customer_id": inactive_cid, "items": [{"product_id": prod_id, "quantity": 1}]},
    )
    assert r_staff_inact.status_code == 400

    r_guest_inact = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Ghost",
            "guest_last_name": "User",
            "guest_phone": "+22997660001",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert r_guest_inact.status_code == 400

    gen, db = _db_session(client)
    try:
        cat = db.get(Category, cat_id)
        assert cat is not None
        cat.is_active = False
        db.commit()
    finally:
        gen.close()

    reg = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Client",
            "last_name": "Actif",
            "phone": "+22997660002",
            "password": "Password123!",
        },
    )
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    r_cat_cust = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={"items": [{"product_id": prod_id, "quantity": 1}]},
    )
    assert r_cat_cust.status_code == 404

    r_cat_staff = client.post(
        "/api/orders",
        headers=admin_headers,
        json={
            "customer_id": client.get("/api/auth/customer/me", headers=cust_headers).json()["id"],
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert r_cat_staff.status_code == 404

