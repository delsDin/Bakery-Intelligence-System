"""Tests de sécurité, visibilité publique, limitation de débit et isolation du module promotions.

Couvre le filtrage strict des offres publiques (masquage des coupons privés de
parrainage, brouillons, offres futures, offres épuisées et compteurs internes),
la protection RBAC de la liste back-office, le masquage côté assistant client,
le rate-limiting IP derrière proxies de confiance et le respect du drapeau
d'activation du module tracking.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.core.modules import module_registry
from app.core.rate_limit import promotion_public_rate_limiter
from app.models import DiscountType, Promotion, UserBehaviorEvent


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _seed_product(client, admin_headers: dict[str, str], suffix: str) -> int:
    cat = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": f"Cat Promo Sec {suffix}", "slug": f"cat-promo-sec-{suffix}"},
    )
    assert cat.status_code == 201
    prod = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat.json()["id"],
            "name": f"Gâteau Promo {suffix}",
            "slug": f"gateau-promo-{suffix}",
            "base_price": "10000.00",
            "min_prep_hours": 0,
        },
    )
    assert prod.status_code == 201
    return prod.json()["id"]


def test_public_promotions_hides_private_inactive_future_and_exhausted(client):
    """Vérifie que GET /api/promotions n'expose que les offres publiques actives non épuisées."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id = _seed_product(client, admin_headers, "vis")
    now = datetime.now(timezone.utc)

    # Compte production (non autorisé sur /admin) et commercial (autorisé via promotions:stats)
    for email, role in (("baker.promo@bakery.com", "production"), ("comm.promo@bakery.com", "commercial")):
        resp = client.post(
            "/api/users",
            headers=admin_headers,
            json={"full_name": role.title(), "email": email, "password": "Password123!", "role_codes": [role]},
        )
        assert resp.status_code == 201
    baker_headers = _login_staff(client, "baker.promo@bakery.com", "Password123!")
    comm_headers = _login_staff(client, "comm.promo@bakery.com", "Password123!")

    # 1. Offre publique active avec image et ciblage produit
    pub_resp = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Offre Vitrine",
            "code": "VITRINE10",
            "image_url": "/media/promos/vitrine.webp",
            "discount_type": "percentage",
            "discount_value": "10.00",
            "start_date": (now - timedelta(days=1)).isoformat(),
            "end_date": (now + timedelta(days=10)).isoformat(),
            "is_active": True,
            "is_public": True,
            "product_ids": [prod_id],
        },
    )
    assert pub_resp.status_code == 201

    # 2. Offre privée VIP (is_public=False)
    priv_resp = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "VIP Secret",
            "code": "VIPSECRET",
            "discount_type": "fixed",
            "discount_value": "3000.00",
            "start_date": (now - timedelta(days=1)).isoformat(),
            "end_date": (now + timedelta(days=10)).isoformat(),
            "is_active": True,
            "is_public": False,
        },
    )
    assert priv_resp.status_code == 201

    # 3. Offres brouillon, future et épuisée
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        db.add_all(
            [
                Promotion(
                    name="Brouillon",
                    code="DRAFT20",
                    discount_type=DiscountType.PERCENTAGE,
                    discount_value=Decimal("20.00"),
                    min_order_amount=Decimal("0.00"),
                    start_date=now - timedelta(days=1),
                    end_date=now + timedelta(days=10),
                    is_active=False,
                    is_public=True,
                ),
                Promotion(
                    name="Campagne Future",
                    code="FUTUR30",
                    discount_type=DiscountType.PERCENTAGE,
                    discount_value=Decimal("30.00"),
                    min_order_amount=Decimal("0.00"),
                    start_date=now + timedelta(days=5),
                    end_date=now + timedelta(days=15),
                    is_active=True,
                    is_public=True,
                ),
                Promotion(
                    name="Offre Épuisée",
                    code="EPUISEE",
                    discount_type=DiscountType.FIXED,
                    discount_value=Decimal("1000.00"),
                    min_order_amount=Decimal("0.00"),
                    start_date=now - timedelta(days=1),
                    end_date=now + timedelta(days=10),
                    max_uses=1,
                    current_uses=1,
                    is_active=True,
                    is_public=True,
                ),
            ]
        )
        db.commit()
    finally:
        gen.close()

    # Liste publique : uniquement VITRINE10, sans compteurs internes, même si active_only=false est transmis
    for url in ("/api/promotions", "/api/promotions?active_only=false"):
        resp = client.get(url)
        assert resp.status_code == 200
        assert resp.headers.get("X-Total-Count") == "1"
        items = resp.json()
        assert [p["code"] for p in items] == ["VITRINE10"]
        assert items[0]["image_url"] == "/media/promos/vitrine.webp"
        assert items[0]["eligible_product_ids"] == [prod_id]
        assert "current_uses" not in items[0]
        assert "max_uses" not in items[0]
        assert "is_active" not in items[0]
        assert "is_public" not in items[0]

    # Route back-office : protégée RBAC et expose toutes les campagnes avec filtres
    assert client.get("/api/promotions/admin").status_code == 401
    assert client.get("/api/promotions/admin", headers=baker_headers).status_code == 403

    admin_all = client.get("/api/promotions/admin", headers=comm_headers)
    assert admin_all.status_code == 200
    assert admin_all.headers.get("X-Total-Count") == "5"
    assert len(admin_all.json()) == 5

    admin_priv = client.get("/api/promotions/admin?is_public=false", headers=admin_headers)
    assert admin_priv.status_code == 200
    assert [p["code"] for p in admin_priv.json()] == ["VIPSECRET"]


def test_referral_discount_coupon_is_private_and_hidden_from_public_and_assistant(client):
    """Vérifie qu'un coupon individuel PARRAIN-* est privé, invisible en public et sur l'assistant."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id = _seed_product(client, admin_headers, "refpriv")

    assert (
        client.patch(
            "/api/settings",
            headers=admin_headers,
            json={
                "referral_enabled": True,
                "referral_reward_type": "discount",
                "referral_reward_value": "1500.00",
                "referral_min_order_amount": "5000.00",
            },
        ).status_code
        == 200
    )

    p_tok = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Parrain", "last_name": "Prive", "phone": "+22997930001", "password": "Password123!"},
    ).json()["access_token"]
    p_headers = {"Authorization": f"Bearer {p_tok}"}
    ref_code = client.get("/api/referrals/me", headers=p_headers).json()["referral_code"]

    f_tok = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Filleul",
            "last_name": "Prive",
            "phone": "+22997930002",
            "password": "Password123!",
            "referral_code": ref_code,
        },
    ).json()["access_token"]
    f_headers = {"Authorization": f"Bearer {f_tok}"}

    order = client.post(
        "/api/orders/customer",
        headers=f_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()
    assert (
        client.post(
            "/api/payments",
            headers=admin_headers,
            json={"order_id": order["id"], "amount": "10000.00", "method": "especes"},
        ).status_code
        == 201
    )
    for st in ("confirmee", "en_preparation", "prete", "livree_ou_retiree", "terminee"):
        assert client.patch(f"/api/orders/{order['id']}/status", headers=admin_headers, json={"status": st}).status_code == 200

    # Le coupon PARRAIN-* existe en base avec is_public=False
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        ref_promo = db.scalar(select(Promotion).where(Promotion.code.like("PARRAIN-%")))
        assert ref_promo is not None
        assert ref_promo.is_public is False
        secret_code = ref_promo.code
    finally:
        gen.close()

    # Absent de GET /api/promotions et de l'assistant client
    assert client.get("/api/promotions").json() == []
    ast_resp = client.post("/api/assistant/customer", json={"question": "Avez-vous des promotions en cours ?"})
    assert ast_resp.status_code == 200
    assert secret_code not in ast_resp.json()["answer"]

    # Mais reste utilisable par le parrain qui connaît son code
    val = client.post(
        "/api/promotions/validate",
        json={"promotion_code": secret_code, "items": [{"product_id": prod_id, "quantity": 1}]},
    )
    assert val.status_code == 200
    assert Decimal(val.json()["discount_amount"]) == Decimal("1500.00")


def test_promotion_public_endpoints_rate_limited_and_ignore_untrusted_xff(client, monkeypatch):
    """Vérifie le rate-limiting IP sur /link et /validate sans contournement par X-Forwarded-For."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id = _seed_product(client, admin_headers, "rl")

    monkeypatch.setattr(settings, "TRUSTED_PROXY_HOSTS", "127.0.0.1,::1")
    promotion_public_rate_limiter.reset()
    try:
        for _ in range(30):
            assert client.get("/api/promotions/link/CODE-INCONNU").status_code == 404
        assert client.get("/api/promotions/link/CODE-INCONNU").status_code == 429
        assert (
            client.get(
                "/api/promotions/link/CODE-INCONNU",
                headers={"X-Forwarded-For": "198.51.100.42"},
            ).status_code
            == 429
        )

        for _ in range(30):
            assert (
                client.post(
                    "/api/promotions/validate",
                    json={"promotion_code": "INCONNU", "items": [{"product_id": prod_id, "quantity": 1}]},
                ).status_code
                == 404
            )
        assert (
            client.post(
                "/api/promotions/validate",
                headers={"X-Forwarded-For": "198.51.100.99"},
                json={"promotion_code": "INCONNU", "items": [{"product_id": prod_id, "quantity": 1}]},
            ).status_code
            == 429
        )
    finally:
        promotion_public_rate_limiter.reset()


def test_promotion_link_respects_tracking_module_toggle_and_exposes_image(client, monkeypatch):
    """Vérifie qu'aucun événement tracking n'est écrit si le module tracking est désactivé."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    now = datetime.now(timezone.utc)
    promo = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Lien Image",
            "share_token": "lien-sec-img",
            "image_url": "/media/promos/banner.webp",
            "discount_type": "fixed",
            "discount_value": "1000.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    )
    assert promo.status_code == 201

    orig_is_enabled = module_registry.is_enabled
    monkeypatch.setattr(module_registry, "is_enabled", lambda name: False if name == "tracking" else orig_is_enabled(name))
    resp_off = client.get("/api/promotions/link/lien-sec-img", params={"session_id": "sess-track-off"})
    assert resp_off.status_code == 200
    assert resp_off.json()["image_url"] == "/media/promos/banner.webp"

    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        assert db.scalar(select(UserBehaviorEvent).where(UserBehaviorEvent.session_id == "sess-track-off")) is None
    finally:
        gen.close()

    monkeypatch.setattr(module_registry, "is_enabled", orig_is_enabled)
    resp_on = client.get("/api/promotions/link/lien-sec-img", params={"session_id": "sess-track-on"})
    assert resp_on.status_code == 200
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        assert db.scalar(select(UserBehaviorEvent).where(UserBehaviorEvent.session_id == "sess-track-on")) is not None
    finally:
        gen.close()

