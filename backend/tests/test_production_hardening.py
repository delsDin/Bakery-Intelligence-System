"""Tests de durcissement production, sécurité applicative et robustesse HTTP.

Couvre l'idempotence du seeding, la protection contre l'auto verrouillage
administrateur, la validation des URL d'images, l'exécution conteneur non root,
les conflits d'unicité sur PATCH (409), l'upload dédié aux preuves de livraison,
le blocage des paiements sur commande annulée et l'en-tête Cache-Control média.
"""

from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

from PIL import Image
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.models import Base, Role, User
from app.seed import DEFAULT_ROLES, seed_roles_and_admin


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


def _make_png_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (64, 64), color=(210, 140, 90)).save(buffer, format="PNG")
    return buffer.getvalue()


def _create_staff_and_headers(client, admin_headers: dict[str, str], email: str, role_codes: list[str]) -> tuple[int, dict[str, str]]:
    create_resp = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": f"Staff {email}",
            "email": email,
            "password": "Password123!",
            "role_codes": role_codes,
        },
    )
    assert create_resp.status_code == 201
    user_id = create_resp.json()["id"]
    login_resp = client.post(
        "/api/auth/staff/login",
        json={"email": email, "password": "Password123!"},
    )
    assert login_resp.status_code == 200
    return user_id, {"Authorization": f"Bearer {login_resp.json()['access_token']}"}


def test_p01_seed_idempotence_and_prod_compose():
    """Vérifie que l'initialisation des rôles et de l'admin est idempotente et appelée en production."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    LocalSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    with LocalSession() as db:
        seed_roles_and_admin(db)
        seed_roles_and_admin(db)

        roles_count = db.scalar(select(func.count(Role.id)))
        admins_count = db.scalar(
            select(func.count(User.id)).where(User.email == settings.DEFAULT_ADMIN_EMAIL)
        )
        assert roles_count == len(DEFAULT_ROLES)
        assert admins_count == 1

    repo_root = Path(__file__).resolve().parents[2]
    compose_prod = (repo_root / "deployment" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "python -m app.seed" in compose_prod


def test_p02_admin_cannot_self_lockout(client):
    """Empêche un administrateur de désactiver son propre compte ou de s'auto retirer le rôle admin."""
    headers = _admin_headers(client)
    me_resp = client.get("/api/auth/staff/me", headers=headers)
    assert me_resp.status_code == 200
    admin_id = me_resp.json()["id"]

    deactivate_resp = client.patch(
        f"/api/users/{admin_id}",
        headers=headers,
        json={"is_active": False},
    )
    assert deactivate_resp.status_code == 400

    strip_role_resp = client.patch(
        f"/api/users/{admin_id}",
        headers=headers,
        json={"role_codes": ["commercial"]},
    )
    assert strip_role_resp.status_code == 400

    ok_resp = client.patch(
        f"/api/users/{admin_id}",
        headers=headers,
        json={"full_name": "Administrateur Principal"},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["full_name"] == "Administrateur Principal"


def test_p03_reject_unsafe_image_urls_and_accept_safe_ones(client):
    """Rejette les schémas d'URL dangereux sur produits, promotions et preuves de livraison."""
    headers = _admin_headers(client)

    cat_resp = client.post(
        "/api/categories",
        headers=headers,
        json={"name": "Entremets", "slug": "entremets-url"},
    )
    assert cat_resp.status_code == 201
    cat_id = cat_resp.json()["id"]

    for bad_url in ("javascript:alert(1)", "data:text/html,<script>alert(1)</script>", "/media/../etc/passwd"):
        bad_prod = client.post(
            "/api/products",
            headers=headers,
            json={
                "category_id": cat_id,
                "name": "Gâteau Test",
                "slug": "gateau-test-bad",
                "base_price": "15000",
                "image_url": bad_url,
            },
        )
        assert bad_prod.status_code == 422

    ok_prod = client.post(
        "/api/products",
        headers=headers,
        json={
            "category_id": cat_id,
            "name": "Gâteau Vanille",
            "slug": "gateau-vanille-ok",
            "base_price": "15000",
            "min_prep_hours": 0,
            "image_url": "/media/products/sample.webp",
        },
    )
    assert ok_prod.status_code == 201
    product_id = ok_prod.json()["id"]

    upd_ok = client.patch(
        f"/api/products/{product_id}",
        headers=headers,
        json={"image_url": "https://cdn.example.com/cake.webp"},
    )
    assert upd_ok.status_code == 200

    upd_bad = client.patch(
        f"/api/products/{product_id}",
        headers=headers,
        json={"image_url": "javascript:void(0)"},
    )
    assert upd_bad.status_code == 422

    now = datetime.now(timezone.utc)
    bad_promo = client.post(
        "/api/promotions",
        headers=headers,
        json={
            "name": "Promo Bad URL",
            "code": "BADURL10",
            "image_url": "javascript:alert(2)",
            "discount_type": "percentage",
            "discount_value": "10",
            "start_date": now.isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    )
    assert bad_promo.status_code == 422

    ok_promo = client.post(
        "/api/promotions",
        headers=headers,
        json={
            "name": "Promo OK URL",
            "code": "OKURL10",
            "image_url": "https://cdn.example.com/promo.webp",
            "discount_type": "percentage",
            "discount_value": "10",
            "start_date": now.isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    )
    assert ok_promo.status_code == 201

    cust_resp = client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Awa", "last_name": "Kone", "phone": "+22997001122"},
    )
    assert cust_resp.status_code == 201
    customer_id = cust_resp.json()["id"]

    order_resp = client.post(
        "/api/orders",
        headers=headers,
        json={
            "customer_id": customer_id,
            "channel": "web",
            "reception_mode": "livraison",
            "delivery": {
                "recipient_name": "Awa Kone",
                "recipient_phone": "+22997001122",
                "address": "Cotonou Centre",
            },
            "items": [{"product_id": product_id, "quantity": 1}],
        },
    )
    assert order_resp.status_code == 201
    order_id = order_resp.json()["id"]
    delivery = order_resp.json()["delivery"]
    delivery_id = delivery["id"]
    pin = delivery["delivery_pin"]

    for st in ("confirmee", "en_preparation", "prete"):
        assert client.patch(f"/api/orders/{order_id}/status", headers=headers, json={"status": st}).status_code == 200

    assert client.post(f"/api/deliveries/{delivery_id}/start", headers=headers).status_code == 200

    bad_confirm = client.post(
        f"/api/deliveries/{delivery_id}/confirm",
        headers=headers,
        json={"pin": pin, "proof_image_url": "javascript:alert(3)"},
    )
    assert bad_confirm.status_code == 422

    ok_confirm = client.post(
        f"/api/deliveries/{delivery_id}/confirm",
        headers=headers,
        json={"pin": pin, "proof_image_url": "/media/proofs/validproof.webp"},
    )
    assert ok_confirm.status_code == 200
    assert ok_confirm.json()["proof_image_url"] == "/media/proofs/validproof.webp"


def test_p04_container_runs_as_non_root_user():
    """Vérifie que l'image conteneur backend bascule vers un utilisateur non privilégié."""
    backend_root = Path(__file__).resolve().parents[1]
    dockerfile_text = (backend_root / "Dockerfile").read_text(encoding="utf-8")
    assert "useradd" in dockerfile_text
    assert "USER appuser" in dockerfile_text
    assert dockerfile_text.index("USER appuser") < dockerfile_text.index("CMD ")


def test_p05_patch_duplicate_conflicts_return_409(client):
    """Vérifie que les doublons sur PATCH retournent 409 Conflict au lieu d'une erreur 500."""
    headers = _admin_headers(client)

    z1 = client.post("/api/deliveries/zones", headers=headers, json={"name": "Zone Nord", "fee": "1000"})
    z2 = client.post("/api/deliveries/zones", headers=headers, json={"name": "Zone Sud", "fee": "1500"})
    assert z1.status_code == 201 and z2.status_code == 201
    assert client.patch(
        f"/api/deliveries/zones/{z2.json()['id']}",
        headers=headers,
        json={"name": "Zone Nord"},
    ).status_code == 409

    u1_id, _ = _create_staff_and_headers(client, headers, "livreur1@bakery.com", ["livreur"])
    u2_id, _ = _create_staff_and_headers(client, headers, "livreur2@bakery.com", ["livreur"])
    c1 = client.post(
        "/api/deliveries/couriers",
        headers=headers,
        json={"user_id": u1_id, "full_name": "Livreur Un", "phone": "+22990111111"},
    )
    c2 = client.post(
        "/api/deliveries/couriers",
        headers=headers,
        json={"user_id": u2_id, "full_name": "Livreur Deux", "phone": "+22990222222"},
    )
    assert c1.status_code == 201 and c2.status_code == 201
    c2_id = c2.json()["id"]
    assert client.patch(
        f"/api/deliveries/couriers/{c2_id}",
        headers=headers,
        json={"phone": "+22990111111"},
    ).status_code == 409
    assert client.patch(
        f"/api/deliveries/couriers/{c2_id}",
        headers=headers,
        json={"user_id": u1_id},
    ).status_code == 409
    assert client.patch(
        f"/api/deliveries/couriers/{c2_id}",
        headers=headers,
        json={"user_id": 999999},
    ).status_code == 404

    s1 = client.post("/api/suppliers", headers=headers, json={"name": "Moulin Alpha"})
    s2 = client.post("/api/suppliers", headers=headers, json={"name": "Moulin Beta"})
    assert s1.status_code == 201 and s2.status_code == 201
    assert client.patch(
        f"/api/suppliers/{s2.json()['id']}",
        headers=headers,
        json={"name": "Moulin Alpha"},
    ).status_code == 409

    i1 = client.post("/api/recipes/ingredients", headers=headers, json={"name": "Farine T45", "unit": "kg"})
    i2 = client.post("/api/recipes/ingredients", headers=headers, json={"name": "Sucre Fin", "unit": "kg"})
    assert i1.status_code == 201 and i2.status_code == 201
    assert client.patch(
        f"/api/recipes/ingredients/{i2.json()['id']}",
        headers=headers,
        json={"name": "Farine T45"},
    ).status_code == 409

    reg1 = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Client",
            "last_name": "Un",
            "phone": "+22997100001",
            "email": "client1@example.com",
            "password": "Password123!",
        },
    )
    reg2 = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Client",
            "last_name": "Deux",
            "phone": "+22997100002",
            "email": "client2@example.com",
            "password": "Password123!",
        },
    )
    assert reg1.status_code == 201 and reg2.status_code == 201
    c2_token = reg2.json()["access_token"]
    c2_me = client.get("/api/auth/customer/me", headers={"Authorization": f"Bearer {c2_token}"})
    assert c2_me.status_code == 200
    c2_customer_id = c2_me.json()["id"]

    assert client.patch(
        "/api/customers/me",
        headers={"Authorization": f"Bearer {c2_token}"},
        json={"email": "client1@example.com"},
    ).status_code == 409

    assert client.patch(
        f"/api/customers/{c2_customer_id}",
        headers=headers,
        json={"email": "client1@example.com"},
    ).status_code == 409


def test_p06_courier_can_upload_delivery_proof_only(client):
    """Autorise le rôle livreur à téléverser une preuve de livraison sans accès à l'upload catalogue."""
    admin_headers = _admin_headers(client)
    _, courier_headers = _create_staff_and_headers(client, admin_headers, "livreur.proof@bakery.com", ["livreur"])

    reg_cust = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Paul",
            "last_name": "Client",
            "phone": "+22997223344",
            "password": "Password123!",
        },
    )
    assert reg_cust.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg_cust.json()['access_token']}"}

    png_bytes = _make_png_bytes()

    proof_resp = client.post(
        "/api/media/delivery-proof",
        headers=courier_headers,
        files={"file": ("preuve.png", png_bytes, "image/png")},
    )
    assert proof_resp.status_code == 201
    body = proof_resp.json()
    assert body["folder"] == "proofs"
    assert body["url"].startswith("/media/proofs/")
    assert body["url"].endswith(".webp")

    forbidden_catalog_upload = client.post(
        "/api/media/upload?folder=products",
        headers=courier_headers,
        files={"file": ("prod.png", png_bytes, "image/png")},
    )
    assert forbidden_catalog_upload.status_code == 403

    forbidden_customer_proof = client.post(
        "/api/media/delivery-proof",
        headers=cust_headers,
        files={"file": ("preuve.png", png_bytes, "image/png")},
    )
    assert forbidden_customer_proof.status_code == 403

    cleanup = client.delete(f"/api/media/proofs/{body['filename']}", headers=admin_headers)
    assert cleanup.status_code == 204


def test_p07_cannot_update_payment_on_cancelled_order(client):
    """Bloque la confirmation d'un paiement en attente si la commande a été annulée entre temps."""
    headers = _admin_headers(client)

    cat_resp = client.post(
        "/api/categories",
        headers=headers,
        json={"name": "Tartes", "slug": "tartes-p07"},
    )
    assert cat_resp.status_code == 201
    prod_resp = client.post(
        "/api/products",
        headers=headers,
        json={
            "category_id": cat_resp.json()["id"],
            "name": "Tarte Citron",
            "slug": "tarte-citron-p07",
            "base_price": "12000",
            "min_prep_hours": 0,
        },
    )
    assert prod_resp.status_code == 201
    cust_resp = client.post(
        "/api/customers",
        headers=headers,
        json={"first_name": "Luc", "last_name": "Mensah", "phone": "+22997334455"},
    )
    assert cust_resp.status_code == 201

    order_resp = client.post(
        "/api/orders",
        headers=headers,
        json={
            "customer_id": cust_resp.json()["id"],
            "channel": "web",
            "fulfillment_type": "pickup",
            "items": [{"product_id": prod_resp.json()["id"], "quantity": 1}],
        },
    )
    assert order_resp.status_code == 201
    order_id = order_resp.json()["id"]

    pay_resp = client.post(
        "/api/payments",
        headers=headers,
        json={
            "order_id": order_id,
            "amount": "12000",
            "method": "mobile_money",
            "status": "en_attente",
        },
    )
    assert pay_resp.status_code == 201
    payment_id = pay_resp.json()["id"]

    cancel_resp = client.patch(
        f"/api/orders/{order_id}/status",
        headers=headers,
        json={"status": "annulee", "reason": "Annulation client"},
    )
    assert cancel_resp.status_code == 200

    confirm_pay = client.patch(
        f"/api/payments/{payment_id}",
        headers=headers,
        json={"status": "confirme"},
    )
    assert confirm_pay.status_code == 400


def test_p08_media_responses_have_immutable_cache_control(client):
    """Vérifie que les fichiers statiques /media/* renvoient Cache-Control immutable."""
    headers = _admin_headers(client)
    png_bytes = _make_png_bytes()

    up_resp = client.post(
        "/api/media/upload?folder=gallery",
        headers=headers,
        files={"file": ("cache_test.png", png_bytes, "image/png")},
    )
    assert up_resp.status_code == 201
    media_url = up_resp.json()["url"]
    filename = up_resp.json()["filename"]

    media_get = client.get(media_url)
    assert media_get.status_code == 200
    assert media_get.headers.get("cache-control") == "public, max-age=31536000, immutable"

    health_get = client.get("/health")
    assert health_get.status_code == 200
    assert "immutable" not in health_get.headers.get("cache-control", "")

    cleanup = client.delete(f"/api/media/gallery/{filename}", headers=headers)
    assert cleanup.status_code == 204

