"""Tests d'intégrité, de machine à états, de bornes PostgreSQL et d'isolation du module deliveries."""

from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.models import AuditLog, Courier, Delivery, DeliveryStatus, User
from app.modules.assistants_whatsapp.staff_commands_service import try_handle_courier_command


def _login_staff(client, email: str, password: str) -> tuple[str, dict[str, str]]:
    """Authentifie un membre du personnel et retourne le jeton et les en-têtes Bearer."""
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return token, {"Authorization": f"Bearer {token}"}


def _create_staff(
    client,
    admin_headers: dict[str, str],
    email: str,
    full_name: str,
    role_codes: list[str],
) -> tuple[int, str, dict[str, str]]:
    """Crée un utilisateur staff avec les rôles demandés et retourne id, token et headers."""
    password = "Password123!"
    created = client.post(
        "/api/users",
        headers=admin_headers,
        json={"full_name": full_name, "email": email, "password": password, "role_codes": role_codes},
    )
    assert created.status_code == 201
    token, headers = _login_staff(client, email, password)
    return created.json()["id"], token, headers


def _seed_product_and_zone(client, admin_headers: dict[str, str], suffix: str) -> tuple[int, int]:
    """Crée un produit actif et une zone active."""
    cat_id = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": f"Cat State {suffix}", "slug": f"cat-state-{suffix}"},
    ).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat_id,
            "name": f"Gateau State {suffix}",
            "slug": f"gateau-state-{suffix}",
            "base_price": "10000.00",
            "min_prep_hours": 0,
        },
    ).json()["id"]
    zone_id = client.post(
        "/api/deliveries/zones",
        headers=admin_headers,
        json={"name": f"Zone State {suffix}", "fee": "1500.00", "estimated_minutes": 30},
    ).json()["id"]
    return prod_id, zone_id


def _create_delivery_order(client, prod_id: int, zone_id: int, phone: str) -> dict:
    """Crée une commande invité avec livraison et retourne la réponse JSON."""
    resp = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Kofi",
            "guest_last_name": "State",
            "guest_phone": phone,
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Kofi State",
                "recipient_phone": phone,
                "address": "Cotonou Rue Test",
                "zone_id": zone_id,
            },
        },
    )
    assert resp.status_code == 201
    return resp.json()


def test_delivery_state_machine_confirm_and_patch_guards(client):
    """Vérifie le blocage des contournements de machine à états sur /confirm et PATCH /api/deliveries/{id}."""
    _, admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id, zone_id = _seed_product_and_zone(client, admin_headers, "sm1")
    u_liv, _, liv_headers = _create_staff(client, admin_headers, "liv.sm1@bakery.com", "Liv SM1", ["livreur"])
    courier = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"user_id": u_liv, "full_name": "Liv SM1", "phone": "+22997610001"},
    ).json()

    # 1. Commande encore 'nouvelle' : confirm_delivery refusé (400) et ordre non modifié
    o1 = _create_delivery_order(client, prod_id, zone_id, "+22997611001")
    d1_id = o1["delivery"]["id"]
    pin1 = o1["delivery"]["delivery_pin"]
    assert client.patch(f"/api/deliveries/{d1_id}", headers=admin_headers, json={"courier_id": courier["id"]}).status_code == 200
    assert client.post(f"/api/deliveries/{d1_id}/confirm", headers=liv_headers, json={"pin": pin1}).status_code == 400
    assert client.get(f"/api/orders/{o1['id']}", headers=admin_headers).json()["status"] == "nouvelle"

    # 2. Désassignation propre (courier_id=None) efface courier_name et repasse en_attente
    unassigned = client.patch(f"/api/deliveries/{d1_id}", headers=admin_headers, json={"courier_id": None})
    assert unassigned.status_code == 200
    assert unassigned.json()["courier_id"] is None
    assert unassigned.json()["courier_name"] is None
    assert unassigned.json()["status"] == "en_attente"

    # Passage direct en 'livree' via PATCH interdit (400)
    assert client.patch(f"/api/deliveries/{d1_id}", headers=admin_headers, json={"status": "livree"}).status_code == 400
    # Passage 'en_cours' via PATCH alors que commande est 'nouvelle' interdit (400)
    assert client.patch(f"/api/deliveries/{d1_id}", headers=admin_headers, json={"status": "en_cours"}).status_code == 400

    # Préparation de la commande jusqu'à 'prete', réaffectation, puis passage 'en_cours' via PATCH avec WebSocket
    for st in ("confirmee", "en_preparation", "prete"):
        assert client.patch(f"/api/orders/{o1['id']}/status", headers=admin_headers, json={"status": st}).status_code == 200
    assert client.patch(f"/api/deliveries/{d1_id}", headers=admin_headers, json={"courier_id": courier["id"]}).status_code == 200

    with client.websocket_connect(f"/api/ws/deliveries/{o1['id']}?guest_token={o1['guest_access_token']}") as ws:
        assert ws.receive_json()["event"] == "snapshot"
        in_transit = client.patch(f"/api/deliveries/{d1_id}", headers=admin_headers, json={"status": "en_cours"})
        assert in_transit.status_code == 200
        assert in_transit.json()["status"] == "en_cours"
        assert client.get(f"/api/orders/{o1['id']}", headers=admin_headers).json()["status"] == "en_livraison_ou_retrait"
        ws_evt = ws.receive_json()
        assert ws_evt["event"] == "updated"
        assert ws_evt["status"] == "en_cours"

    # Impossible de désassigner un livreur pendant une livraison en_cours
    assert client.patch(f"/api/deliveries/{d1_id}", headers=admin_headers, json={"courier_id": None}).status_code == 400

    # Échec livraison puis réaffectation autorisée car la commande n'est pas annulée
    assert client.patch(f"/api/deliveries/{d1_id}", headers=admin_headers, json={"status": "echec"}).status_code == 200
    # Impossible de confirmer une livraison en échec
    assert client.post(f"/api/deliveries/{d1_id}/confirm", headers=liv_headers, json={"pin": pin1}).status_code == 400
    reassigned = client.patch(f"/api/deliveries/{d1_id}", headers=admin_headers, json={"courier_id": courier["id"]})
    assert reassigned.status_code == 200
    assert reassigned.json()["status"] == "assignee"

    # Confirmation valide puis verrouillage définitif de PATCH sur livraison livrée
    assert client.post(f"/api/deliveries/{d1_id}/confirm", headers=liv_headers, json={"pin": pin1}).status_code == 200
    assert client.patch(f"/api/deliveries/{d1_id}", headers=admin_headers, json={"status": "en_attente"}).status_code == 400
    assert client.patch(f"/api/deliveries/{d1_id}", headers=admin_headers, json={"courier_id": courier["id"]}).status_code == 400

    # 3. Commande annulée -> confirm et PATCH refusés (400)
    o2 = _create_delivery_order(client, prod_id, zone_id, "+22997611002")
    d2_id = o2["delivery"]["id"]
    assert client.patch(f"/api/deliveries/{d2_id}", headers=admin_headers, json={"courier_id": courier["id"]}).status_code == 200
    assert client.patch(f"/api/orders/{o2['id']}/status", headers=admin_headers, json={"status": "annulee"}).status_code == 200
    assert client.post(f"/api/deliveries/{d2_id}/confirm", headers=liv_headers, json={"pin": o2["delivery"]["delivery_pin"]}).status_code == 400
    assert client.patch(f"/api/deliveries/{d2_id}", headers=admin_headers, json={"courier_id": courier["id"]}).status_code == 400

    # 4. delivery_pin NULL en base -> confirm refusé (400, jamais accepté)
    o3 = _create_delivery_order(client, prod_id, zone_id, "+22997611003")
    d3_id = o3["delivery"]["id"]
    assert client.patch(f"/api/deliveries/{d3_id}", headers=admin_headers, json={"courier_id": courier["id"]}).status_code == 200
    for st in ("confirmee", "en_preparation", "prete"):
        assert client.patch(f"/api/orders/{o3['id']}/status", headers=admin_headers, json={"status": st}).status_code == 200
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        d3 = db.get(Delivery, d3_id)
        assert d3 is not None
        d3.delivery_pin = None
        db.commit()
    finally:
        gen.close()
    assert client.post(f"/api/deliveries/{d3_id}/confirm", headers=liv_headers, json={"pin": "999999"}).status_code == 400

    # Audit logs présents pour update_delivery, create_delivery_zone et create_courier
    gen2 = client.app.dependency_overrides[get_db]()
    db2 = next(gen2)
    try:
        actions = set(db2.scalars(select(AuditLog.action)).all())
        assert {"create_delivery_zone", "create_courier", "update_delivery"}.issubset(actions)
    finally:
        gen2.close()


def test_delivery_zones_couriers_null_rejection_pg_bounds_and_role_validation(client):
    """Vérifie le rejet en 422 des null/bornes PG, l'unicité lower(name) et le rôle livreur."""
    _, admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    u_prod, _, _ = _create_staff(client, admin_headers, "prod.pg@bakery.com", "Prod PG", ["production"])
    u_liv_off, _, _ = _create_staff(client, admin_headers, "livoff.pg@bakery.com", "Liv Off", ["livreur"])
    u_liv_ok, _, _ = _create_staff(client, admin_headers, "livok.pg@bakery.com", "Liv OK", ["livreur"])

    # Désactivation du compte u_liv_off
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        user_off = db.get(User, u_liv_off)
        assert user_off is not None
        user_off.is_active = False
        db.commit()
    finally:
        gen.close()

    # Pagination hors bornes -> 422 sur toutes les listes
    for path in (
        "/api/deliveries/zones",
        "/api/deliveries/zones/admin",
        "/api/deliveries/couriers",
        "/api/deliveries/courier/mine",
        "/api/deliveries",
    ):
        assert client.get(path, headers=admin_headers, params={"skip": -1}).status_code == 422
        assert client.get(path, headers=admin_headers, params={"limit": 0}).status_code == 422
        assert client.get(path, headers=admin_headers, params={"limit": 201}).status_code == 422

    # Zones : rejet chaînes blanches, débordements PG, et unicité insensible à la casse
    assert client.post("/api/deliveries/zones", headers=admin_headers, json={"name": "   ", "fee": "1000"}).status_code == 422
    assert client.post("/api/deliveries/zones", headers=admin_headers, json={"name": "BigFee", "fee": "999999999999.00"}).status_code == 422
    assert client.post("/api/deliveries/zones", headers=admin_headers, json={"name": "BigMin", "fee": "1000", "estimated_minutes": 99999}).status_code == 422

    z = client.post("/api/deliveries/zones", headers=admin_headers, json={"name": "  Ganhi Nord  ", "fee": "1200.00"}).json()
    assert z["name"] == "Ganhi Nord"
    assert client.post("/api/deliveries/zones", headers=admin_headers, json={"name": "ganhi nord", "fee": "1200.00"}).status_code == 409

    # PATCH zone : null explicites et nom vide -> 422 (jamais 500, et GET /zones reste 200)
    for bad_zone_patch in (
        {"name": None},
        {"fee": None},
        {"estimated_minutes": None},
        {"is_active": None},
        {"name": ""},
        {"name": "  "},
    ):
        assert client.patch(f"/api/deliveries/zones/{z['id']}", headers=admin_headers, json=bad_zone_patch).status_code == 422
    assert client.get("/api/deliveries/zones").status_code == 200

    # Livreurs : rejet téléphone invalide, vehicle_type > 60, compte production ou désactivé
    assert (
        client.post(
            "/api/deliveries/couriers",
            headers=admin_headers,
            json={"full_name": "Bad Phone", "phone": "not-a-phone"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/deliveries/couriers",
            headers=admin_headers,
            json={"full_name": "Long Veh", "phone": "+22997620001", "vehicle_type": "V" * 61},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/deliveries/couriers",
            headers=admin_headers,
            json={"user_id": u_prod, "full_name": "Wrong Role", "phone": "+22997620002"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/deliveries/couriers",
            headers=admin_headers,
            json={"user_id": u_liv_off, "full_name": "Inactive User", "phone": "+22997620003"},
        ).status_code
        == 400
    )

    c_resp = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"user_id": u_liv_ok, "full_name": "  Livreur Valide  ", "phone": "+229 97 62 00 04", "vehicle_type": "  Moto  "},
    )
    assert c_resp.status_code == 201
    c_body = c_resp.json()
    assert c_body["full_name"] == "Livreur Valide"
    assert c_body["phone"] == "+22997620004"
    assert c_body["vehicle_type"] == "Moto"

    # PATCH livreur : null explicites et valeurs invalides -> 422
    for bad_courier_patch in (
        {"full_name": None},
        {"phone": None},
        {"is_active": None},
        {"full_name": ""},
        {"phone": "abc"},
    ):
        assert client.patch(f"/api/deliveries/couriers/{c_body['id']}", headers=admin_headers, json=bad_courier_patch).status_code == 422

    # Liste livreurs expose X-Total-Count
    r_couriers = client.get("/api/deliveries/couriers", headers=admin_headers)
    assert r_couriers.status_code == 200
    assert r_couriers.headers["X-Total-Count"] == "1"

    # PATCH delivery avec status=None -> 422 (jamais 500)
    prod_id, _ = _seed_product_and_zone(client, admin_headers, "pgd")
    order = _create_delivery_order(client, prod_id, z["id"], "+22997620099")
    assert client.patch(f"/api/deliveries/{order['delivery']['id']}", headers=admin_headers, json={"status": None}).status_code == 422


def test_deliveries_disabled_in_assistants_and_whatsapp_courier_guards(client, monkeypatch):
    """Vérifie la garde deliveries dans l'assistant et les sécurités de try_handle_courier_command."""
    _, admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id, zone_id = _seed_product_and_zone(client, admin_headers, "wa1")
    u_liv, _, _ = _create_staff(client, admin_headers, "liv.wa1@bakery.com", "Liv WA1", ["livreur"])
    courier = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"user_id": u_liv, "full_name": "Liv WA1", "phone": "+22997630001"},
    ).json()

    order = _create_delivery_order(client, prod_id, zone_id, "+22997631001")
    did = order["delivery"]["id"]
    pin = order["delivery"]["delivery_pin"]
    assert client.patch(f"/api/deliveries/{did}", headers=admin_headers, json={"courier_id": courier["id"]}).status_code == 200

    # 1. Module deliveries désactivé -> assistant client ne divulgue pas les zones
    monkeypatch.setattr(settings, "DISABLED_MODULES", "deliveries")
    ast_resp = client.post("/api/assistant/customer", json={"question": "Quels sont vos frais de livraison ?"})
    assert ast_resp.status_code == 200
    assert ast_resp.json()["data"]["zones"] == []
    assert "Zone State wa1" not in ast_resp.json()["answer"]

    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        liv_user = db.get(User, u_liv)
        assert liv_user is not None
        # try_handle_courier_command retourne None quand deliveries est désactivé
        assert try_handle_courier_command(db, command_text="mes livraisons", staff=liv_user) is None

        # Réactivation du module deliveries
        monkeypatch.setattr(settings, "DISABLED_MODULES", "")

        # Commande encore 'nouvelle' : confirmation PIN refusée par WhatsApp
        res_not_ready = try_handle_courier_command(db, command_text=f"livrer #{did} pin {pin}", staff=liv_user)
        assert res_not_ready is not None
        assert res_not_ready["intent"] == "courier_delivery_not_ready"

        # Livreur désactivé (Courier.is_active=False) ne peut plus accéder à la tournée WhatsApp
        c_obj = db.get(Courier, courier["id"])
        assert c_obj is not None
        c_obj.is_active = False
        db.commit()
        res_inactive = try_handle_courier_command(db, command_text="mes livraisons", staff=liv_user)
        assert res_inactive is not None
        assert res_inactive["data"]["deliveries"] == []

        # Réactivation livreur + passage commande en 'prete' -> start puis confirm OK, puis double start refusé
        c_obj.is_active = True
        db.commit()
        for st in ("confirmee", "en_preparation", "prete"):
            assert client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": st}).status_code == 200
        db.expire_all()

        res_start = try_handle_courier_command(db, command_text=f"demarrer livraison #{did}", staff=liv_user)
        assert res_start is not None
        assert res_start["intent"] == "courier_delivery_started"

        res_start_again = try_handle_courier_command(db, command_text=f"demarrer livraison #{did}", staff=liv_user)
        assert res_start_again is not None
        assert res_start_again["intent"] == "courier_delivery_invalid_status"

        res_confirm = try_handle_courier_command(db, command_text=f"livrer #{did} pin {pin}", staff=liv_user)
        assert res_confirm is not None
        assert res_confirm["intent"] == "courier_delivery_confirmed"

        res_confirm_again = try_handle_courier_command(db, command_text=f"livrer #{did} pin {pin}", staff=liv_user)
        assert res_confirm_again is not None
        assert res_confirm_again["intent"] == "courier_delivery_invalid_status"
        assert db.get(Delivery, did).status == DeliveryStatus.DELIVERED  # type: ignore[union-attr]
    finally:
        gen.close()

