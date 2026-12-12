"""Tests automatisés du portail livreur, de la confirmation par PIN et du suivi GPS temps réel.

Couvre la liaison compte utilisateur livreur, l'isolement des tournées entre
livreurs, la génération du code PIN à 6 chiffres, le démarrage de tournée, la
remontée GPS, la diffusion WebSocket temps réel, la vérification du PIN, le
cloisonnement entre clients et les cas d'erreur.
"""

import pytest
from starlette.websockets import WebSocketDisconnect

from app.core.config import settings


def _login_staff(client, email: str, password: str) -> tuple[str, dict[str, str]]:
    """Authentifie un membre du personnel et retourne le jeton et les en-têtes."""
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return token, {"Authorization": f"Bearer {token}"}


def test_courier_portal_pin_confirmation_and_realtime_websocket(client):
    """Valide le cycle complet livreur, le flux WebSocket temps réel et les contrôles de sécurité."""
    _, admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Création de deux comptes livreurs distincts pour vérifier l'isolation
    u1 = client.post(
        "/api/users",
        headers=admin_headers,
        json={"full_name": "Livreur Un", "email": "liv1@bakery.com", "password": "Password123!", "role_codes": ["livreur"]},
    ).json()
    u2 = client.post(
        "/api/users",
        headers=admin_headers,
        json={"full_name": "Livreur Deux", "email": "liv2@bakery.com", "password": "Password123!", "role_codes": ["livreur"]},
    ).json()

    c1 = client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"user_id": u1["id"], "full_name": "Livreur Un", "phone": "+22997440001", "vehicle_type": "Moto"},
    ).json()
    client.post(
        "/api/deliveries/couriers",
        headers=admin_headers,
        json={"user_id": u2["id"], "full_name": "Livreur Deux", "phone": "+22997440002", "vehicle_type": "Moto"},
    )

    _, liv1_headers = _login_staff(client, "liv1@bakery.com", "Password123!")
    _, liv2_headers = _login_staff(client, "liv2@bakery.com", "Password123!")

    # Catalogue + zone
    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Gateaux", "slug": "gateaux-liv"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Moka", "slug": "moka-liv", "base_price": "12000.00"},
    ).json()["id"]
    zone_id = client.post(
        "/api/deliveries/zones",
        headers=admin_headers,
        json={"name": "Ganhi", "fee": "1500.00", "estimated_minutes": 25},
    ).json()["id"]

    # Deux clients distincts pour vérifier le cloisonnement du suivi GPS
    cust1_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Client", "last_name": "Un", "phone": "+22997441001", "password": "Password123!"},
    ).json()["access_token"]
    cust1_headers = {"Authorization": f"Bearer {cust1_token}"}

    cust2_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Client", "last_name": "Deux", "phone": "+22997441002", "password": "Password123!"},
    ).json()["access_token"]
    cust2_headers = {"Authorization": f"Bearer {cust2_token}"}

    # Commande avec livraison -> PIN 6 chiffres généré automatiquement
    order = client.post(
        "/api/orders/customer",
        headers=cust1_headers,
        json={
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Client Un",
                "recipient_phone": "+22997441001",
                "address": "Avenue Clozel, Ganhi",
                "zone_id": zone_id,
            },
        },
    ).json()
    delivery = order["delivery"]
    delivery_id = delivery["id"]
    pin = delivery["delivery_pin"]
    assert pin is not None and len(pin) == 6 and pin.isdigit()

    # Affectation au livreur 1
    assert client.patch(f"/api/deliveries/{delivery_id}", headers=admin_headers, json={"courier_id": c1["id"]}).status_code == 200
    assert len(client.get("/api/deliveries/courier/mine", headers=liv1_headers).json()) == 1
    assert client.get("/api/deliveries/courier/mine", headers=liv2_headers).json() == []

    # Livreur 2 ne peut pas démarrer, géolocaliser ni confirmer cette livraison (403)
    assert client.post(f"/api/deliveries/{delivery_id}/start", headers=liv2_headers).status_code == 403
    assert (
        client.post(f"/api/deliveries/{delivery_id}/location", headers=liv2_headers, json={"latitude": 6.37, "longitude": 2.42}).status_code
        == 403
    )

    # Remontée GPS avant démarrage refusée (400)
    assert (
        client.post(f"/api/deliveries/{delivery_id}/location", headers=liv1_headers, json={"latitude": 6.37, "longitude": 2.42}).status_code
        == 400
    )

    # Coordonnées invalides refusées (422)
    assert (
        client.post(f"/api/deliveries/{delivery_id}/location", headers=liv1_headers, json={"latitude": 120.0, "longitude": 2.42}).status_code
        == 422
    )

    # Passage de la commande jusqu'au statut prête avant démarrage de la tournée
    for st in ("confirmee", "en_preparation", "prete"):
        assert client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": st}).status_code == 200

    # Démarrage de la tournée par livreur 1
    started = client.post(f"/api/deliveries/{delivery_id}/start", headers=liv1_headers)
    assert started.status_code == 200
    assert started.json()["status"] == "en_cours"
    assert client.get(f"/api/orders/{order['id']}", headers=admin_headers).json()["status"] == "en_livraison_ou_retrait"

    # Client 2 interdit sur le suivi REST (403) et WebSocket (1008)
    assert client.get(f"/api/deliveries/order/{order['id']}/tracking", headers=cust2_headers).status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/api/ws/deliveries/{order['id']}?token={cust2_token}") as ws_bad:
            ws_bad.receive_json()

    # Client 1 se connecte au WebSocket temps réel et reçoit instantanément le snapshot puis la position GPS et la confirmation
    with client.websocket_connect(f"/api/ws/deliveries/{order['id']}?token={cust1_token}") as ws:
        snap = ws.receive_json()
        assert snap["event"] == "snapshot"
        assert snap["status"] == "en_cours"

        # Livreur 1 envoie sa position GPS
        loc_resp = client.post(
            f"/api/deliveries/{delivery_id}/location",
            headers=liv1_headers,
            json={"latitude": 6.3654, "longitude": 2.4183},
        )
        assert loc_resp.status_code == 200

        live_loc = ws.receive_json()
        assert live_loc["event"] == "location"
        assert live_loc["latitude"] == 6.3654
        assert live_loc["longitude"] == 2.4183

        # Suivi REST renvoie la même position
        track_rest = client.get(f"/api/deliveries/order/{order['id']}/tracking", headers=cust1_headers).json()
        assert track_rest["latitude"] == 6.3654
        assert track_rest["longitude"] == 2.4183

        # Mauvais code PIN refusé (400)
        wrong_pin = "000000" if pin != "000000" else "111111"
        assert (
            client.post(f"/api/deliveries/{delivery_id}/confirm", headers=liv1_headers, json={"pin": wrong_pin}).status_code
            == 400
        )

        # Confirmation valide avec le bon PIN et preuve photo
        confirmed = client.post(
            f"/api/deliveries/{delivery_id}/confirm",
            headers=liv1_headers,
            json={"pin": pin, "proof_image_url": "/media/gallery/preuve.webp"},
        )
        assert confirmed.status_code == 200
        assert confirmed.json()["status"] == "livree"
        assert confirmed.json()["confirmed_at"] is not None

        delivered_evt = ws.receive_json()
        assert delivered_evt["event"] == "delivered"
        assert delivered_evt["status"] == "livree"
        assert delivered_evt["proof_image_url"] == "/media/gallery/preuve.webp"

    # Après confirmation, la commande est livrée et aucune mise à jour GPS ni double confirmation n'est possible
    assert client.get(f"/api/orders/{order['id']}", headers=admin_headers).json()["status"] == "livree_ou_retiree"
    assert (
        client.post(f"/api/deliveries/{delivery_id}/location", headers=liv1_headers, json={"latitude": 6.37, "longitude": 2.42}).status_code
        == 400
    )
    assert client.post(f"/api/deliveries/{delivery_id}/confirm", headers=liv1_headers, json={"pin": pin}).status_code == 400

