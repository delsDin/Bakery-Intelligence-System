"""Tests CRUD back-office, filtres de recherche, déclaration d'échec et coordonnées GPS des livraisons."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.websockets import WebSocketDisconnect

from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import guest_order_rate_limiter
from app.models import AuditLog, Delivery, DeliveryStatus
from app.modules.deliveries import service as delivery_service
from app.modules.deliveries.schemas import (
    CourierCreate,
    CourierUpdate,
    DeliveryFailRequest,
    DeliveryUpdate,
    DeliveryZoneCreate,
    DeliveryZoneUpdate,
    LocationUpdateRequest,
)
from app.modules.deliveries.service import DeliveryTrackingHub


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
    """Crée un compte personnel et retourne identifiant, jeton et en-têtes."""
    password = "Password123!"
    created = client.post(
        "/api/users",
        headers=admin_headers,
        json={"full_name": full_name, "email": email, "password": password, "role_codes": role_codes},
    )
    assert created.status_code == 201
    token, headers = _login_staff(client, email, password)
    return created.json()["id"], token, headers


def _seed_product(client, admin_headers: dict[str, str], suffix: str) -> int:
    """Crée une catégorie et un produit actif."""
    cat_id = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": f"Cat Mgmt Deliv {suffix}", "slug": f"cat-mgmt-deliv-{suffix}"},
    ).json()["id"]
    prod = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat_id,
            "name": f"Gateau Mgmt {suffix}",
            "slug": f"gateau-mgmt-deliv-{suffix}",
            "base_price": "10000.00",
            "min_prep_hours": 0,
        },
    )
    assert prod.status_code == 201
    return prod.json()["id"]


def test_delivery_detail_destination_coords_and_filters(client):
    """Vérifie GET /{id}, les coordonnées GPS de destination, zone unifiée et les filtres q/ids."""
    _, admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    _, _, prod_headers = _create_staff(client, admin_headers, "prod.dm@bakery.com", "Prod DM", ["production"])
    _, _, comm_headers = _create_staff(client, admin_headers, "comm.dm@bakery.com", "Comm DM", ["commercial"])
    u_liv1, _, liv1_headers = _create_staff(client, admin_headers, "liv1.dm@bakery.com", "Liv1 DM", ["livreur"])
    prod_id = _seed_product(client, admin_headers, "flt")

    z_special = client.post(
        "/api/deliveries/zones",
        headers=admin_headers,
        json={"name": "Zone_100% VIP", "fee": "1500.00", "estimated_minutes": 25},
    ).json()
    z_other = client.post(
        "/api/deliveries/zones",
        headers=admin_headers,
        json={"name": "Zone Sud", "fee": "2000.00", "estimated_minutes": 40},
    ).json()
    c1 = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"user_id": u_liv1, "full_name": "Moussa Express", "phone": "+22997710001", "vehicle_type": "Tricycle"},
    ).json()
    c2 = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"full_name": "Saliou Velo", "phone": "+22997710002", "vehicle_type": "Velo", "is_active": False},
    ).json()

    o1 = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Nadia",
            "guest_last_name": "Alpha",
            "guest_phone": "+22997711001",
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Nadia Alpha",
                "recipient_phone": "+22997711001",
                "address": "Boulevard Marina 42",
                "zone_id": z_special["id"],
                "destination_latitude": 6.3512,
                "destination_longitude": 2.4315,
            },
        },
    ).json()
    o2 = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Koffi",
            "guest_last_name": "Beta",
            "guest_phone": "+22997711002",
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Koffi Beta",
                "recipient_phone": "+22997711002",
                "address": "Quartier Cadjehoun",
                "zone_id": z_other["id"],
            },
        },
    ).json()

    d1_id = o1["delivery"]["id"]
    assert client.patch(f"/api/deliveries/{d1_id}", headers=admin_headers, json={"courier_id": c1["id"]}).status_code == 200

    # GET /{id} : coordonnées destination exposées, PIN visible pour commercial/admin, masqué pour production, 403 livreur, 404 inexistant
    det_comm = client.get(f"/api/deliveries/{d1_id}", headers=comm_headers)
    assert det_comm.status_code == 200
    assert det_comm.json()["destination_latitude"] == 6.3512
    assert det_comm.json()["destination_longitude"] == 2.4315
    assert det_comm.json()["delivery_pin"] == o1["delivery"]["delivery_pin"]

    det_prod = client.get(f"/api/deliveries/{d1_id}", headers=prod_headers)
    assert det_prod.status_code == 200
    assert det_prod.json()["delivery_pin"] is None
    assert det_prod.json()["destination_latitude"] == 6.3512

    assert client.get(f"/api/deliveries/{d1_id}", headers=liv1_headers).status_code == 403
    assert client.get("/api/deliveries/999999", headers=admin_headers).status_code == 404

    # Portail livreur /mine expose aussi destination_latitude/longitude sans PIN
    mine = client.get("/api/deliveries/courier/mine", headers=liv1_headers).json()
    assert len(mine) == 1
    assert mine[0]["destination_latitude"] == 6.3512
    assert mine[0]["destination_longitude"] == 2.4315
    assert "delivery_pin" not in mine[0]

    # Suivi REST expose zone + destination_latitude/longitude (aligné WebSocket)
    track = client.get(f"/api/deliveries/order/{o1['id']}/tracking", params={"guest_token": o1["guest_access_token"]})
    assert track.status_code == 200
    assert track.json()["zone"] == "Zone_100% VIP"
    assert track.json()["destination_latitude"] == 6.3512
    assert track.json()["destination_longitude"] == 2.4315

    # Filtre q échappé sur /zones/admin
    rz = client.get("/api/deliveries/zones/admin", headers=comm_headers, params={"q": "100%"})
    assert rz.status_code == 200
    assert rz.headers["X-Total-Count"] == "1"
    assert [z["id"] for z in rz.json()] == [z_special["id"]]

    # Filtre q sur /couriers (nom, téléphone, véhicule, actifs/inactifs)
    rc_veh = client.get("/api/deliveries/couriers", headers=comm_headers, params={"active_only": "false", "q": "tricycle"})
    assert rc_veh.status_code == 200
    assert [c["id"] for c in rc_veh.json()] == [c1["id"]]
    rc_inact = client.get("/api/deliveries/couriers", headers=comm_headers, params={"active_only": "false", "q": "velo"})
    assert rc_inact.status_code == 200
    assert [c["id"] for c in rc_inact.json()] == [c2["id"]]

    # Filtres combinés sur GET /api/deliveries
    rd_courier = client.get("/api/deliveries", headers=comm_headers, params={"courier_id": c1["id"]})
    assert rd_courier.headers["X-Total-Count"] == "1"
    assert [d["id"] for d in rd_courier.json()] == [d1_id]

    rd_zone = client.get("/api/deliveries", headers=comm_headers, params={"zone_id": z_other["id"]})
    assert rd_zone.headers["X-Total-Count"] == "1"
    assert [d["order_id"] for d in rd_zone.json()] == [o2["id"]]

    rd_order = client.get("/api/deliveries", headers=comm_headers, params={"order_id": o1["id"]})
    assert [d["id"] for d in rd_order.json()] == [d1_id]

    rd_q = client.get("/api/deliveries", headers=comm_headers, params={"q": "marina"})
    assert rd_q.headers["X-Total-Count"] == "1"
    assert [d["id"] for d in rd_q.json()] == [d1_id]


def test_courier_fail_delivery_and_safe_deletions(client):
    """Vérifie POST /{id}/fail avec WebSocket/AuditLog et DELETE sécurisé sur zones et livreurs."""
    _, admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    _, _, comm_headers = _create_staff(client, admin_headers, "comm.fd@bakery.com", "Comm FD", ["commercial"])
    _, _, prod_headers = _create_staff(client, admin_headers, "prod.fd@bakery.com", "Prod FD", ["production"])
    u_liv1, _, liv1_headers = _create_staff(client, admin_headers, "liv1.fd@bakery.com", "Liv1 FD", ["livreur"])
    u_liv2, _, liv2_headers = _create_staff(client, admin_headers, "liv2.fd@bakery.com", "Liv2 FD", ["livreur"])
    prod_id = _seed_product(client, admin_headers, "fd")

    z_used = client.post("/api/deliveries/zones", headers=admin_headers, json={"name": "Zone Utilisee", "fee": "1000.00"}).json()
    z_unused = client.post("/api/deliveries/zones", headers=admin_headers, json={"name": "Zone Inutilisee", "fee": "1000.00"}).json()
    c_used = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"user_id": u_liv1, "full_name": "Liv Utilise", "phone": "+22997720001"},
    ).json()
    c_unused = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"user_id": u_liv2, "full_name": "Liv Inutilise", "phone": "+22997720002"},
    ).json()

    order = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Paul",
            "guest_last_name": "Fail",
            "guest_phone": "+22997721001",
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Paul Fail",
                "recipient_phone": "+22997721001",
                "address": "Rue Fermée",
                "zone_id": z_used["id"],
            },
        },
    ).json()
    did = order["delivery"]["id"]
    assert client.patch(f"/api/deliveries/{did}", headers=admin_headers, json={"courier_id": c_used["id"]}).status_code == 200
    for st in ("confirmee", "en_preparation", "prete"):
        assert client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": st}).status_code == 200
    assert client.post(f"/api/deliveries/{did}/start", headers=liv1_headers).status_code == 200

    # POST /{id}/fail : autre livreur -> 403, motif blanc -> 422, livreur assigné -> 200 + WS failed + AuditLog
    assert client.post(f"/api/deliveries/{did}/fail", headers=liv2_headers, json={"reason": "Client absent"}).status_code == 403
    assert client.post(f"/api/deliveries/{did}/fail", headers=liv1_headers, json={"reason": "  "}).status_code == 422

    with client.websocket_connect(f"/api/ws/deliveries/{order['id']}?guest_token={order['guest_access_token']}") as ws:
        assert ws.receive_json()["event"] == "snapshot"
        failed = client.post(
            f"/api/deliveries/{did}/fail",
            headers=liv1_headers,
            json={"reason": "Client injoignable après 3 appels"},
        )
        assert failed.status_code == 200
        assert failed.json()["status"] == "echec"
        assert "delivery_pin" not in failed.json()
        ws_evt = ws.receive_json()
        assert ws_evt["event"] == "failed"
        assert ws_evt["status"] == "echec"

    # Double déclaration d'échec refusée (400)
    assert client.post(f"/api/deliveries/{did}/fail", headers=liv1_headers, json={"reason": "Encore absent"}).status_code == 400
    assert client.post("/api/deliveries/999999/fail", headers=admin_headers, json={"reason": "Inexistante"}).status_code == 404

    # DELETE zones : commercial 403, utilisée 409, inutilisée 204, inexistante 404
    assert client.delete(f"/api/deliveries/zones/{z_unused['id']}", headers=comm_headers).status_code == 403
    assert client.delete(f"/api/deliveries/zones/{z_used['id']}", headers=admin_headers).status_code == 409
    assert client.delete(f"/api/deliveries/zones/{z_unused['id']}", headers=admin_headers).status_code == 204
    assert client.delete(f"/api/deliveries/zones/{z_unused['id']}", headers=admin_headers).status_code == 404

    # DELETE livreurs : production 403, utilisé 409, inutilisé 204, inexistant 404
    assert client.delete(f"/api/deliveries/couriers/{c_unused['id']}", headers=prod_headers).status_code == 403
    assert client.delete(f"/api/deliveries/couriers/{c_used['id']}", headers=comm_headers).status_code == 409
    assert client.delete(f"/api/deliveries/couriers/{c_unused['id']}", headers=comm_headers).status_code == 204
    assert client.delete(f"/api/deliveries/couriers/{c_unused['id']}", headers=comm_headers).status_code == 404

    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        fail_log = db.scalar(select(AuditLog).where(AuditLog.action == "fail_delivery", AuditLog.entity_id == str(did)))
        assert fail_log is not None
        assert "Client injoignable" in (fail_log.details or "")
        del_zone_log = db.scalar(select(AuditLog).where(AuditLog.action == "delete_delivery_zone"))
        del_courier_log = db.scalar(select(AuditLog).where(AuditLog.action == "delete_courier"))
        assert del_zone_log is not None and del_courier_log is not None
    finally:
        gen.close()


def test_deliveries_edge_cases_hub_conflicts_and_ws_guards(client, monkeypatch):
    """Couvre les cas limites de schémas, erreurs 404/409, IntegrityError, hub WS et module désactivé."""
    _, admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    u_liv_no_profile, _, liv_no_profile_headers = _create_staff(
        client, admin_headers, "noprofile@bakery.com", "Sans Profil", ["livreur"]
    )
    assert u_liv_no_profile > 0
    prod_id = _seed_product(client, admin_headers, "edge")

    # 1. Validations de schémas limites (blancs, NaN/inf, motif trop court)
    with pytest.raises(ValidationError):
        CourierCreate(full_name="   ", phone="+22997730001")
    c_blank_veh = CourierCreate(full_name="Nom OK", phone="+22997730001", vehicle_type="   ")
    assert c_blank_veh.vehicle_type is None
    with pytest.raises(ValidationError):
        CourierUpdate(full_name="   ")
    cu_blank_veh = CourierUpdate(vehicle_type="   ")
    assert cu_blank_veh.vehicle_type is None
    assert DeliveryUpdate(courier_name="   ").courier_name is None
    assert DeliveryUpdate(courier_name="  Moussa  ").courier_name == "Moussa"
    with pytest.raises(ValidationError):
        LocationUpdateRequest(latitude=float("nan"), longitude=2.4)
    with pytest.raises(ValidationError):
        LocationUpdateRequest(latitude=6.3, longitude=float("inf"))
    with pytest.raises(ValidationError):
        DeliveryFailRequest(reason="a ")

    # 2. Zones et livreurs : 404, 409 doublon téléphone, mise à jour valide
    z1 = client.post("/api/deliveries/zones", headers=admin_headers, json={"name": "Edge Zone", "fee": "1000.00"}).json()
    assert client.patch("/api/deliveries/zones/999999", headers=admin_headers, json={"fee": "1200.00"}).status_code == 404
    assert client.patch(f"/api/deliveries/zones/{z1['id']}", headers=admin_headers, json={"fee": "1300.00"}).status_code == 200

    c1 = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"full_name": "Edge Liv", "phone": "+22997730010", "vehicle_type": "Moto"},
    ).json()
    assert (
        client.post(
            "/api/deliveries/couriers",
            headers=admin_headers,
            json={"full_name": "Dup Phone", "phone": "+22997730010"},
        ).status_code
        == 409
    )
    assert client.patch("/api/deliveries/couriers/999999", headers=admin_headers, json={"full_name": "X Y"}).status_code == 404
    assert (
        client.patch(
            f"/api/deliveries/couriers/{c1['id']}",
            headers=admin_headers,
            json={"vehicle_type": "Scooter", "is_active": False},
        ).status_code
        == 200
    )

    # 3. Livreur sans profil /courier/mine -> liste vide avec X-Total-Count=0 ; 404 sur routes /start /location /confirm /patch
    r_empty_mine = client.get("/api/deliveries/courier/mine", headers=liv_no_profile_headers)
    assert r_empty_mine.status_code == 200
    assert r_empty_mine.headers["X-Total-Count"] == "0"
    assert r_empty_mine.json() == []

    assert client.post("/api/deliveries/999999/start", headers=admin_headers).status_code == 404
    assert (
        client.post("/api/deliveries/999999/location", headers=admin_headers, json={"latitude": 6.3, "longitude": 2.4}).status_code
        == 404
    )
    assert client.post("/api/deliveries/999999/confirm", headers=admin_headers, json={"pin": "123456"}).status_code == 404
    assert client.patch("/api/deliveries/999999", headers=admin_headers, json={"courier_name": "Test"}).status_code == 404

    # 4. Commande avec livraison : status_filter, courier inactif 404, start déjà en_cours 400, fail commande annulée 400, PATCH courier_name/scheduled_at
    order = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Luc",
            "guest_last_name": "Edge",
            "guest_phone": "+22997731001",
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Luc Edge",
                "recipient_phone": "+22997731001",
                "address": "Cotonou Edge",
                "zone_id": z1["id"],
            },
        },
    ).json()
    did = order["delivery"]["id"]

    assert client.get("/api/deliveries", headers=admin_headers, params={"status_filter": "en_attente"}).headers["X-Total-Count"] == "1"
    # Assigner un livreur inactif (c1) -> 404
    assert client.patch(f"/api/deliveries/{did}", headers=admin_headers, json={"courier_id": c1["id"]}).status_code == 404
    # Mettre à jour courier_name + scheduled_at sans changer de statut
    sched = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
    assert (
        client.patch(
            f"/api/deliveries/{did}",
            headers=admin_headers,
            json={"courier_name": "Partenaire Externe", "scheduled_at": sched},
        ).status_code
        == 200
    )
    # Démarrer puis redémarrer -> 400
    for st in ("confirmee", "en_preparation", "prete"):
        assert client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": st}).status_code == 200
    assert client.post(f"/api/deliveries/{did}/start", headers=admin_headers).status_code == 200
    assert client.post(f"/api/deliveries/{did}/start", headers=admin_headers).status_code == 400
    # Transition invalide en_cours -> assignee -> 400
    assert client.patch(f"/api/deliveries/{did}", headers=admin_headers, json={"status": "assignee"}).status_code == 400

    # Fail sur commande déjà annulée -> 400
    order_c = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Eve",
            "guest_last_name": "Cancel",
            "guest_phone": "+22997731002",
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Eve Cancel",
                "recipient_phone": "+22997731002",
                "address": "Cotonou Cancel",
                "zone_id": z1["id"],
            },
        },
    ).json()
    assert client.patch(f"/api/orders/{order_c['id']}/status", headers=admin_headers, json={"status": "annulee"}).status_code == 200
    gen_fc = client.app.dependency_overrides[get_db]()
    db_fc = next(gen_fc)
    try:
        d_fc = db_fc.get(Delivery, order_c["delivery"]["id"])
        assert d_fc is not None
        d_fc.status = DeliveryStatus.ASSIGNED
        db_fc.commit()
    finally:
        gen_fc.close()
    assert (
        client.post(f"/api/deliveries/{order_c['delivery']['id']}/fail", headers=admin_headers, json={"reason": "Annulee"}).status_code
        == 400
    )

    # 5. Tracking REST avec JWT invalide -> 403 ; WebSocket cas limites (désactivé, type invalide, commande inexistante, rate-limit invité)
    assert client.get(f"/api/deliveries/order/{order['id']}/tracking", headers={"Authorization": "Bearer bad.jwt"}).status_code == 403

    monkeypatch.setattr(settings, "DISABLED_MODULES", "deliveries")
    with pytest.raises(Exception) as exc_dis:
        with client.websocket_connect(f"/api/ws/deliveries/{order['id']}") as ws_dis:
            ws_dis.receive_json()
    assert getattr(exc_dis.value, "status_code", None) == 404 or getattr(exc_dis.value, "code", None) == 1008
    monkeypatch.setattr(settings, "DISABLED_MODULES", "")

    with pytest.raises(WebSocketDisconnect) as exc_bad_msg:
        with client.websocket_connect(f"/api/ws/deliveries/{order['id']}") as ws_bm:
            ws_bm.send_json({"type": "hello"})
            ws_bm.receive_json()
    assert exc_bad_msg.value.code == 1008

    with pytest.raises(WebSocketDisconnect) as exc_not_found:
        with client.websocket_connect("/api/ws/deliveries/999999?token=invalid") as ws_nf:
            ws_nf.receive_json()
    assert exc_not_found.value.code == 1008

    monkeypatch.setattr(guest_order_rate_limiter, "_max_requests", 1)
    guest_order_rate_limiter.reset()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/api/ws/deliveries/{order['id']}?guest_token=WRONG1") as ws_rl1:
            ws_rl1.receive_json()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/api/ws/deliveries/{order['id']}?guest_token=WRONG2") as ws_rl2:
            ws_rl2.receive_json()

    # 6. Tests directs du hub (dead socket cleanup, capacité) et capture IntegrityError -> 409
    class _DeadWS:
        def __init__(self) -> None:
            self.closed_code: int | None = None

        async def accept(self) -> None:
            return None

        async def close(self, code: int = 1000) -> None:
            self.closed_code = code

        async def send_json(self, payload: dict) -> None:
            raise RuntimeError("socket closed")

    hub = DeliveryTrackingHub(max_connections_per_order=1, max_total_connections=1)
    ws_dead = _DeadWS()
    ws_over = _DeadWS()
    assert hub.register(10, ws_dead) is True  # type: ignore[arg-type]
    assert hub.register(10, ws_over) is False  # type: ignore[arg-type]
    assert asyncio.run(hub.connect(10, ws_over)) is False  # type: ignore[arg-type]
    assert ws_over.closed_code == 1013
    asyncio.run(hub.broadcast(10, {"event": "ping"}))
    assert hub.active_connections_count() == 0

    gen_ie = client.app.dependency_overrides[get_db]()
    db_ie = next(gen_ie)
    try:
        assert delivery_service.resolve_tracking_actor(db_ie, "not-a-jwt") is None

        def _raise_integrity(*args, **kwargs):
            raise IntegrityError("SQL", {}, Exception("unique"))

        monkeypatch.setattr(db_ie, "commit", _raise_integrity)
        with pytest.raises(HTTPException) as e1:
            delivery_service.create_delivery_zone(
                db_ie, DeliveryZoneCreate(name="Unique Z", fee=Decimal("500.00")), admin_user_id=1
            )
        assert e1.value.status_code == 409

        with pytest.raises(HTTPException) as e2:
            delivery_service.update_delivery_zone(
                db_ie, z1["id"], DeliveryZoneUpdate(fee=Decimal("900.00")), admin_user_id=1
            )
        assert e2.value.status_code == 409

        with pytest.raises(HTTPException) as e3:
            delivery_service.create_courier(
                db_ie, CourierCreate(full_name="Unique C", phone="+22997739999"), staff_user_id=1
            )
        assert e3.value.status_code == 409

        with pytest.raises(HTTPException) as e4:
            delivery_service.update_courier(
                db_ie, c1["id"], CourierUpdate(full_name="Updated C"), staff_user_id=1
            )
        assert e4.value.status_code == 409
    finally:
        gen_ie.close()

