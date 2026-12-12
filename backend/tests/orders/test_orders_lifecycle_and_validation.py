"""Tests du cycle de vie, des transitions RBAC, des promotions et de la validation des commandes.

Vérifie les invariants de la machine à états (interdiction de court-circuiter le
statut en livraison ou de clôturer une commande impayée), la restriction du rôle
production aux transitions d'atelier, la clôture en échec de la livraison lors
d'une annulation, le plafonnement et la tolérance de casse des promotions, la
reprise sur collision de référence et les bornes strictes de validation.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.models import DiscountType, Promotion
from app.modules.orders import service as order_service


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _seed_product(client, admin_headers: dict[str, str], suffix: str) -> int:
    cat = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": f"Cat Cycle {suffix}", "slug": f"cat-cycle-{suffix}"},
    )
    assert cat.status_code == 201
    prod = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat.json()["id"],
            "name": f"Gâteau Cycle {suffix}",
            "slug": f"gateau-cycle-{suffix}",
            "base_price": "10000.00",
            "min_prep_hours": 0,
        },
    )
    assert prod.status_code == 201
    return prod.json()["id"]


def _register_customer(client, phone: str) -> dict[str, str]:
    reg = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Client",
            "last_name": "Cycle",
            "phone": phone,
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201
    return {"Authorization": f"Bearer {reg.json()['access_token']}"}


def test_delivery_order_cannot_skip_out_for_delivery_or_complete_unpaid(client):
    """Impose le passage en livraison avant remise et exige un solde nul avant clôture."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id = _seed_product(client, admin_headers, "sm")
    cust_headers = _register_customer(client, "+22997710001")

    # 1. Commande en livraison
    deliv_order = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Client Cycle",
                "recipient_phone": "+22997710001",
                "address": "Cotonou Haie Vive",
                "fee": "1500.00",
            },
        },
    ).json()
    oid = deliv_order["id"]

    for st in ("confirmee", "en_preparation", "prete"):
        assert client.patch(f"/api/orders/{oid}/status", headers=admin_headers, json={"status": st}).status_code == 200

    # Saut direct prete -> livree_ou_retiree interdit en mode livraison
    skip_resp = client.patch(
        f"/api/orders/{oid}/status",
        headers=admin_headers,
        json={"status": "livree_ou_retiree"},
    )
    assert skip_resp.status_code == 400

    # Passage régulier par en_livraison_ou_retrait -> livree_ou_retiree autorisé
    assert (
        client.patch(
            f"/api/orders/{oid}/status",
            headers=admin_headers,
            json={"status": "en_livraison_ou_retrait"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/orders/{oid}/status",
            headers=admin_headers,
            json={"status": "livree_ou_retiree"},
        ).status_code
        == 200
    )

    # Clôture refusée tant que balance_due > 0
    unpaid_close = client.patch(
        f"/api/orders/{oid}/status",
        headers=admin_headers,
        json={"status": "terminee"},
    )
    assert unpaid_close.status_code == 400

    # Après règlement complet, la clôture passe
    pay = client.post(
        "/api/payments",
        headers=admin_headers,
        json={"order_id": oid, "amount": "11500.00", "method": "especes"},
    )
    assert pay.status_code == 201
    assert (
        client.patch(
            f"/api/orders/{oid}/status",
            headers=admin_headers,
            json={"status": "terminee"},
        ).status_code
        == 200
    )

    # 2. En mode retrait, le passage prete -> livree_ou_retiree reste autorisé
    pickup = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()
    for st in ("confirmee", "en_preparation", "prete", "livree_ou_retiree"):
        assert (
            client.patch(f"/api/orders/{pickup['id']}/status", headers=admin_headers, json={"status": st}).status_code
            == 200
        )


def test_production_role_restricted_to_workshop_transitions(client):
    """Limite le rôle production aux seuls statuts d'atelier (attente production, préparation, prête)."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id = _seed_product(client, admin_headers, "rbac")
    cust_headers = _register_customer(client, "+22997720001")

    baker_user = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Chef Pâtissier",
            "email": "chef.cycle@bakery.com",
            "password": "Password123!",
            "role_codes": ["production"],
        },
    )
    assert baker_user.status_code == 201
    baker_headers = _login_staff(client, "chef.cycle@bakery.com", "Password123!")

    order = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()
    oid = order["id"]

    # Production ne peut ni confirmer, ni annuler, ni refuser
    for forbidden_st in ("confirmee", "annulee", "refusee"):
        assert (
            client.patch(f"/api/orders/{oid}/status", headers=baker_headers, json={"status": forbidden_st}).status_code
            == 403
        )

    # Admin confirme ; production fait avancer l'atelier
    assert client.patch(f"/api/orders/{oid}/status", headers=admin_headers, json={"status": "confirmee"}).status_code == 200
    for workshop_st in ("en_attente_production", "en_preparation", "prete"):
        assert (
            client.patch(f"/api/orders/{oid}/status", headers=baker_headers, json={"status": workshop_st}).status_code
            == 200
        )

    # Production ne peut ni marquer livrée/retirée ni clôturer
    assert (
        client.patch(
            f"/api/orders/{oid}/status",
            headers=baker_headers,
            json={"status": "livree_ou_retiree"},
        ).status_code
        == 403
    )


def test_cancelling_order_marks_delivery_failed(client):
    """Vérifie que l'annulation ou le refus d'une commande passe sa livraison associée en échec."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id = _seed_product(client, admin_headers, "canceldeliv")
    cust_headers = _register_customer(client, "+22997730001")

    order = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "livraison",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Client Annul",
                "recipient_phone": "+22997730001",
                "address": "Cotonou Akpakpa",
                "fee": "1000.00",
            },
        },
    ).json()
    assert order["delivery"]["status"] == "en_attente"

    cancelled = client.patch(
        f"/api/orders/{order['id']}/status",
        headers=admin_headers,
        json={"status": "annulee"},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["delivery"]["status"] == "echec"


def test_promotion_percentage_capped_case_insensitive_and_blocked_on_zero_subtotal(client):
    """Vérifie le plafonnement des remises > 100 %, la recherche insensible à la casse et le rejet sur 0 FCFA."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id = _seed_product(client, admin_headers, "promo")
    cust_headers = _register_customer(client, "+22997740001")

    now = datetime.now(timezone.utc)
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        db.add_all(
            [
                Promotion(
                    name="Promo Noël",
                    code="NOEL2026",
                    discount_type=DiscountType.PERCENTAGE,
                    discount_value=Decimal("10.00"),
                    min_order_amount=Decimal("0.00"),
                    start_date=now - timedelta(days=1),
                    end_date=now + timedelta(days=10),
                    is_active=True,
                ),
                Promotion(
                    name="Promo Héritée 150%",
                    code="LEGACY150",
                    discount_type=DiscountType.PERCENTAGE,
                    discount_value=Decimal("150.00"),
                    min_order_amount=Decimal("0.00"),
                    start_date=now - timedelta(days=1),
                    end_date=now + timedelta(days=10),
                    is_active=True,
                ),
            ]
        )
        db.commit()
    finally:
        gen.close()

    # 1. Code saisi en minuscules -> accepté
    r_lower = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={"promotion_code": "noel2026", "items": [{"product_id": prod_id, "quantity": 1}]},
    )
    assert r_lower.status_code == 201
    assert Decimal(r_lower.json()["discount_amount"]) == Decimal("1000.00")

    # 2. Promotion > 100 % plafonnée au sous-total (pas d'erreur 500)
    r_cap = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={"promotion_code": "legacy150", "items": [{"product_id": prod_id, "quantity": 1}]},
    )
    assert r_cap.status_code == 201
    assert Decimal(r_cap.json()["discount_amount"]) == Decimal("10000.00")
    assert Decimal(r_cap.json()["total_amount"]) == Decimal("0.00")

    # 3. Commande 100 % sur mesure (sous-total 0) : promotion refusée et compteur non incrémenté
    r_zero = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "promotion_code": "NOEL2026",
            "items": [{"product_id": None, "custom_product_name": "Pièce montée sur devis", "quantity": 1}],
        },
    )
    assert r_zero.status_code == 400
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        uses = db.scalar(select(Promotion.current_uses).where(Promotion.code == "NOEL2026"))
        assert uses == 1
    finally:
        gen.close()


def test_order_validation_bounds_and_pagination_guards(client):
    """Vérifie les bornes de pagination, longueurs texte, quantités, GPS et champs invités."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id = _seed_product(client, admin_headers, "bounds")
    cust_headers = _register_customer(client, "+22997750001")

    # Pagination négative ou nulle rejetée (évite erreur PostgreSQL)
    assert client.get("/api/orders?skip=-1", headers=admin_headers).status_code == 422
    assert client.get("/api/orders?limit=0", headers=admin_headers).status_code == 422
    assert client.get("/api/orders/customer/mine?skip=-1", headers=cust_headers).status_code == 422
    assert client.get("/api/orders/customer/mine?limit=0", headers=cust_headers).status_code == 422

    # Débordements de champs texte, quantité et taille de panier
    assert (
        client.post(
            "/api/orders/customer",
            headers=cust_headers,
            json={"items": [{"product_id": prod_id, "quantity": 1, "custom_message": "A" * 256}]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/orders/customer",
            headers=cust_headers,
            json={"requested_slot": "S" * 81, "items": [{"product_id": prod_id, "quantity": 1}]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/orders/customer",
            headers=cust_headers,
            json={"items": [{"product_id": prod_id, "quantity": 501}]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/orders/customer",
            headers=cust_headers,
            json={"items": [{"product_id": prod_id, "quantity": 1}] * 51},
        ).status_code
        == 422
    )

    # Validation DeliveryInput (nom blanc, téléphone invalide, adresse courte, GPS hors bornes)
    bad_deliveries = [
        {"recipient_name": "   ", "recipient_phone": "+22997750001", "address": "Cotonou Centre"},
        {"recipient_name": "Amina", "recipient_phone": "pas-un-tel", "address": "Cotonou Centre"},
        {"recipient_name": "Amina", "recipient_phone": "+22997750001", "address": "  "},
        {
            "recipient_name": "Amina",
            "recipient_phone": "+22997750001",
            "address": "Cotonou Centre",
            "destination_latitude": 95.0,
        },
        {
            "recipient_name": "Amina",
            "recipient_phone": "+22997750001",
            "address": "Cotonou Centre",
            "destination_longitude": -200.0,
        },
    ]
    for bad_deliv in bad_deliveries:
        resp = client.post(
            "/api/orders/customer",
            headers=cust_headers,
            json={
                "reception_mode": "livraison",
                "items": [{"product_id": prod_id, "quantity": 1}],
                "delivery": bad_deliv,
            },
        )
        assert resp.status_code == 422

    # Noms invités composés uniquement d'espaces rejetés
    blank_guest = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "   ",
            "guest_last_name": "   ",
            "guest_phone": "+22997750002",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert blank_guest.status_code == 422


def test_order_reference_collision_retries_cleanly(client, monkeypatch):
    """Vérifie qu'une collision sur la référence commande déclenche un réessai transparent sans 500."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id = _seed_product(client, admin_headers, "retry")
    cust_headers = _register_customer(client, "+22997760001")

    first = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={"items": [{"product_id": prod_id, "quantity": 1}]},
    )
    assert first.status_code == 201
    existing_ref = first.json()["reference"]

    refs = iter([existing_ref, "CMD-20261211-UNIQUE99"])
    monkeypatch.setattr(order_service, "_generate_order_ref", lambda: next(refs))

    second = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={"items": [{"product_id": prod_id, "quantity": 1}]},
    )
    assert second.status_code == 201
    assert second.json()["reference"] == "CMD-20261211-UNIQUE99"

