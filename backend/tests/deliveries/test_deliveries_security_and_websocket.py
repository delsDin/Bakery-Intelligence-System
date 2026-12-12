"""Tests de sécurité, confidentialité, cloisonnement GPS et WebSocket du module deliveries."""

from starlette.websockets import WebSocketDisconnect
import pytest

from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import guest_order_rate_limiter
from app.modules.deliveries import router as deliveries_router
from app.modules.deliveries.service import tracking_hub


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
    """Crée un compte personnel et retourne son identifiant, son jeton et ses en-têtes."""
    password = "Password123!"
    created = client.post(
        "/api/users",
        headers=admin_headers,
        json={"full_name": full_name, "email": email, "password": password, "role_codes": role_codes},
    )
    assert created.status_code == 201
    token, headers = _login_staff(client, email, password)
    return created.json()["id"], token, headers


def _seed_delivery_scenario(client, admin_headers: dict[str, str], suffix: str) -> dict:
    """Prépare un produit, une zone active, une zone inactive, deux livreurs et une commande invité."""
    cat_id = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": f"Cat Deliv Sec {suffix}", "slug": f"cat-deliv-sec-{suffix}"},
    ).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat_id,
            "name": f"Gateau Deliv {suffix}",
            "slug": f"gateau-deliv-{suffix}",
            "base_price": "10000.00",
            "min_prep_hours": 0,
        },
    ).json()["id"]
    z_active = client.post(
        "/api/deliveries/zones",
        headers=admin_headers,
        json={"name": f"Zone Active {suffix}", "fee": "1500.00", "estimated_minutes": 30, "is_active": True},
    ).json()
    z_inactive = client.post(
        "/api/deliveries/zones",
        headers=admin_headers,
        json={"name": f"Zone Inactive {suffix}", "fee": "2000.00", "estimated_minutes": 45, "is_active": False},
    ).json()

    u_liv1, t_liv1, h_liv1 = _create_staff(client, admin_headers, f"liv1.{suffix}@bakery.com", "Livreur 1", ["livreur"])
    u_liv2, t_liv2, h_liv2 = _create_staff(client, admin_headers, f"liv2.{suffix}@bakery.com", "Livreur 2", ["livreur"])
    c1 = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"user_id": u_liv1, "full_name": "Livreur 1", "phone": f"+2299711{suffix[-4:].zfill(4)}"},
    ).json()
    c2 = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"user_id": u_liv2, "full_name": "Livreur 2", "phone": f"+2299722{suffix[-4:].zfill(4)}"},
    ).json()

    guest_order = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Amina",
            "guest_last_name": "Client",
            "guest_phone": f"+2299733{suffix[-4:].zfill(4)}",
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Amina Client",
                "recipient_phone": f"+2299733{suffix[-4:].zfill(4)}",
                "address": "Cotonou Rue 10",
                "zone_id": z_active["id"],
            },
        },
    ).json()

    assert (
        client.patch(
            f"/api/deliveries/{guest_order['delivery']['id']}",
            headers=admin_headers,
            json={"courier_id": c1["id"]},
        ).status_code
        == 200
    )

    return {
        "order": guest_order,
        "delivery_id": guest_order["delivery"]["id"],
        "pin": guest_order["delivery"]["delivery_pin"],
        "guest_token": guest_order["guest_access_token"],
        "zone_active": z_active,
        "zone_inactive": z_inactive,
        "c1": c1,
        "c2": c2,
        "t_liv1": t_liv1,
        "h_liv1": h_liv1,
        "t_liv2": t_liv2,
        "h_liv2": h_liv2,
    }


def test_delivery_pin_masked_for_production_and_zones_public_vs_admin(client):
    """Vérifie le masquage du PIN pour production et la séparation zones publiques vs admin."""
    _, admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    _, _, prod_headers = _create_staff(client, admin_headers, "prod.dsec@bakery.com", "Production", ["production"])
    _, _, comm_headers = _create_staff(client, admin_headers, "comm.dsec@bakery.com", "Commercial", ["commercial"])
    _, _, fin_headers = _create_staff(client, admin_headers, "fin.dsec@bakery.com", "Finances", ["stocks_finances"])
    ctx = _seed_delivery_scenario(client, admin_headers, "1001")

    # GET /api/deliveries : admin et commercial voient le PIN, production reçoit delivery_pin=None
    r_adm = client.get("/api/deliveries", headers=admin_headers)
    assert r_adm.status_code == 200
    assert r_adm.headers["X-Total-Count"] == "1"
    assert r_adm.json()[0]["delivery_pin"] == ctx["pin"]

    r_comm = client.get("/api/deliveries", headers=comm_headers)
    assert r_comm.status_code == 200
    assert r_comm.json()[0]["delivery_pin"] == ctx["pin"]

    r_prod = client.get("/api/deliveries", headers=prod_headers)
    assert r_prod.status_code == 200
    assert r_prod.json()[0]["delivery_pin"] is None

    # GET /api/deliveries/zones (public) : uniquement les zones actives même avec active_only=false
    r_pub_zones = client.get("/api/deliveries/zones", params={"active_only": "false"})
    assert r_pub_zones.status_code == 200
    assert r_pub_zones.headers["X-Total-Count"] == "1"
    assert [z["id"] for z in r_pub_zones.json()] == [ctx["zone_active"]["id"]]

    # GET /api/deliveries/zones/admin : protégé par deliveries:list, retourne actives + inactives
    assert client.get("/api/deliveries/zones/admin").status_code == 401
    assert client.get("/api/deliveries/zones/admin", headers=fin_headers).status_code == 403
    assert client.get("/api/deliveries/zones/admin", headers=ctx["h_liv1"]).status_code == 403

    r_adm_zones = client.get("/api/deliveries/zones/admin", headers=comm_headers)
    assert r_adm_zones.status_code == 200
    assert r_adm_zones.headers["X-Total-Count"] == "2"
    assert {z["id"] for z in r_adm_zones.json()} == {ctx["zone_active"]["id"], ctx["zone_inactive"]["id"]}

    r_adm_active = client.get("/api/deliveries/zones/admin", headers=comm_headers, params={"active_only": "true"})
    assert r_adm_active.status_code == 200
    assert [z["id"] for z in r_adm_active.json()] == [ctx["zone_active"]["id"]]


def test_tracking_isolation_anti_oracle_and_xff_rate_limit(client, monkeypatch):
    """Vérifie le cloisonnement GPS entre livreurs/rôles, l'anti-oracle et le rate-limit IP fiable."""
    _, admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    _, t_fin, fin_headers = _create_staff(client, admin_headers, "fin.trk@bakery.com", "Finances", ["stocks_finances"])
    _, _, prod_headers = _create_staff(client, admin_headers, "prod.trk@bakery.com", "Production", ["production"])
    ctx = _seed_delivery_scenario(client, admin_headers, "1002")
    order_id = ctx["order"]["id"]

    # Livreur 1 assigné : autorisé REST + WebSocket
    assert client.get(f"/api/deliveries/order/{order_id}/tracking", headers=ctx["h_liv1"]).status_code == 200
    with client.websocket_connect(f"/api/ws/deliveries/{order_id}") as ws_liv1:
        ws_liv1.send_json({"type": "auth", "token": ctx["t_liv1"]})
        assert ws_liv1.receive_json()["order_id"] == order_id

    # Livreur 2 non assigné et stocks_finances : refusés REST (403) et WebSocket (1008)
    assert client.get(f"/api/deliveries/order/{order_id}/tracking", headers=ctx["h_liv2"]).status_code == 403
    assert client.get(f"/api/deliveries/order/{order_id}/tracking", headers=fin_headers).status_code == 403
    for bad_token in (ctx["t_liv2"], t_fin):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(f"/api/ws/deliveries/{order_id}") as ws_bad:
                ws_bad.send_json({"type": "auth", "token": bad_token})
                ws_bad.receive_json()

    # Production (autorisé) voit la commande existante (200) et reçoit 404 sur inexistante
    assert client.get(f"/api/deliveries/order/{order_id}/tracking", headers=prod_headers).status_code == 200
    assert client.get("/api/deliveries/order/999999/tracking", headers=prod_headers).status_code == 404

    # Anti-oracle : anonyme reçoit 401 sur commande existante ET inexistante
    assert client.get(f"/api/deliveries/order/{order_id}/tracking").status_code == 401
    assert client.get("/api/deliveries/order/999999/tracking").status_code == 401

    # Anti-oracle + anti-spoofing X-Forwarded-For sur guest_token
    monkeypatch.setattr(settings, "TRUSTED_PROXY_HOSTS", "127.0.0.1")
    monkeypatch.setattr(guest_order_rate_limiter, "_max_requests", 2)
    guest_order_rate_limiter.reset()

    assert (
        client.get(
            f"/api/deliveries/order/{order_id}/tracking",
            params={"guest_token": "BAD1"},
            headers={"X-Forwarded-For": "198.51.100.1"},
        ).status_code
        == 403
    )
    assert (
        client.get(
            "/api/deliveries/order/999999/tracking",
            params={"guest_token": "BAD2"},
            headers={"X-Forwarded-For": "198.51.100.2"},
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/deliveries/order/{order_id}/tracking",
            params={"guest_token": ctx["guest_token"]},
            headers={"X-Forwarded-For": "198.51.100.3"},
        ).status_code
        == 429
    )


def test_websocket_releases_db_session_supports_guest_auth_timeout_and_limits(client, monkeypatch):
    """Vérifie la libération immédiate de session DB, l'auth invité WS, le timeout et le plafond connexions."""
    _, admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    ctx = _seed_delivery_scenario(client, admin_headers, "1003")
    order_id = ctx["order"]["id"]
    delivery_id = ctx["delivery_id"]

    # Passage de la commande en prête et démarrage de la livraison pour tester le broadcast live
    for st in ("confirmee", "en_preparation", "prete"):
        assert client.patch(f"/api/orders/{order_id}/status", headers=admin_headers, json={"status": st}).status_code == 200
    assert client.post(f"/api/deliveries/{delivery_id}/start", headers=ctx["h_liv1"]).status_code == 200

    # Instrumentation de get_db pour vérifier qu'aucune session DB ne reste ouverte pendant la boucle WebSocket
    original_provider = client.app.dependency_overrides[get_db]
    open_sessions = 0

    def tracked_get_db():
        nonlocal open_sessions
        open_sessions += 1
        gen = original_provider()
        try:
            yield next(gen)
        finally:
            try:
                next(gen)
            except StopIteration:
                pass
            else:
                gen.close()
            open_sessions -= 1

    client.app.dependency_overrides[get_db] = tracked_get_db
    try:
        # 1. Connexion WebSocket invité par premier message JSON auth + vérification session DB fermée
        with client.websocket_connect(f"/api/ws/deliveries/{order_id}") as ws_guest:
            ws_guest.send_json({"type": "auth", "guest_token": ctx["guest_token"]})
            snap = ws_guest.receive_json()
            assert snap["event"] == "snapshot"
            assert snap["order_id"] == order_id
            # La session DB utilisée pour l'auth est déjà fermée pendant que le socket reste ouvert
            assert open_sessions == 0

            # Réception d'une position GPS diffusée en temps réel
            loc = client.post(
                f"/api/deliveries/{delivery_id}/location",
                headers=ctx["h_liv1"],
                json={"latitude": 6.3701, "longitude": 2.4202},
            )
            assert loc.status_code == 200
            evt = ws_guest.receive_json()
            assert evt["event"] == "location"
            assert evt["latitude"] == 6.3701

            # 2. Plafond de connexions par commande appliqué (max=1 alors qu'une connexion est déjà active)
            monkeypatch.setattr(tracking_hub, "max_connections_per_order", 1)
            with pytest.raises(WebSocketDisconnect) as exc_cap:
                with client.websocket_connect(f"/api/ws/deliveries/{order_id}?guest_token={ctx['guest_token']}") as ws_extra:
                    ws_extra.receive_json()
            assert exc_cap.value.code == 1013
            monkeypatch.setattr(tracking_hub, "max_connections_per_order", 20)

        # 3. Mauvais guest_token en WebSocket -> fermeture 1008
        with pytest.raises(WebSocketDisconnect) as exc_bad:
            with client.websocket_connect(f"/api/ws/deliveries/{order_id}") as ws_bad:
                ws_bad.send_json({"type": "auth", "guest_token": "faux-jeton"})
                ws_bad.receive_json()
        assert exc_bad.value.code == 1008

        # 4. Timeout si le client n'envoie jamais de message auth -> fermeture 1008
        monkeypatch.setattr(deliveries_router, "WS_AUTH_TIMEOUT_SECONDS", 0.05)
        with pytest.raises(WebSocketDisconnect) as exc_to:
            with client.websocket_connect(f"/api/ws/deliveries/{order_id}") as ws_silent:
                ws_silent.receive_json()
        assert exc_to.value.code == 1008
        assert open_sessions == 0
    finally:
        client.app.dependency_overrides[get_db] = original_provider

