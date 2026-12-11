"""Tests back-office CRUD, nettoyage média, édition avant usage et statistiques SQL des promotions."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select

from app.core import storage_service
from app.core.config import settings
from app.core.database import get_db
from app.models import AuditLog, BehaviorEventType, UserBehaviorEvent


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    """Authentifie un membre du personnel et retourne les en-têtes Bearer."""
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _create_staff(
    client,
    admin_headers: dict[str, str],
    email: str,
    full_name: str,
    roles: list[str],
) -> dict[str, str]:
    """Crée un compte staff avec les rôles demandés et retourne ses en-têtes Bearer."""
    password = "StaffPassword123!"
    resp = client.post(
        "/api/users",
        headers=admin_headers,
        json={"email": email, "full_name": full_name, "password": password, "role_codes": roles},
    )
    assert resp.status_code == 201
    return _login_staff(client, email, password)


def _seed_product(
    client,
    admin_headers: dict[str, str],
    suffix: str,
    price: str = "10000.00",
    packaging_cost: str = "1500.00",
) -> int:
    """Crée une catégorie et un produit actif avec coût d'emballage."""
    cat_id = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": f"Cat Mgmt {suffix}", "slug": f"cat-mgmt-{suffix}"},
    ).json()["id"]
    prod = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat_id,
            "name": f"Gateau Mgmt {suffix}",
            "slug": f"gateau-mgmt-{suffix}",
            "base_price": price,
            "packaging_cost": packaging_cost,
        },
    )
    assert prod.status_code == 201
    return prod.json()["id"]


def test_admin_detail_search_q_and_rbac(client):
    """Vérifie GET /{id}, le filtre de recherche q échappé sur /admin et le contrôle RBAC."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    commercial_headers = _create_staff(client, admin_headers, "com.mgmt@bakery.com", "Commercial Mgmt", ["commercial"])
    prod_headers = _create_staff(client, admin_headers, "prod.mgmt@bakery.com", "Production Mgmt", ["production"])
    now = datetime.now(timezone.utc)

    promo_vanille = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Offre 100% Vanille",
            "code": "VANILLE_VIP",
            "description": "Edition speciale gousses",
            "discount_type": "fixed",
            "discount_value": "1000.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    ).json()
    promo_choco = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Offre Chocolat",
            "code": "CHOCO2026",
            "description": "Tablette noire",
            "discount_type": "percentage",
            "discount_value": "10.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    ).json()

    # GET /{id} : anonyme 401, production 403, commercial/admin 200, inexistant 404
    assert client.get(f"/api/promotions/{promo_vanille['id']}").status_code == 401
    assert client.get(f"/api/promotions/{promo_vanille['id']}", headers=prod_headers).status_code == 403
    detail = client.get(f"/api/promotions/{promo_vanille['id']}", headers=commercial_headers)
    assert detail.status_code == 200
    assert detail.json()["code"] == "VANILLE_VIP"
    assert client.get("/api/promotions/999999", headers=admin_headers).status_code == 404

    # Filtre q sur nom, code, description et échappement des jokers % / _
    r_pct = client.get("/api/promotions/admin", headers=commercial_headers, params={"q": "100%"})
    assert r_pct.status_code == 200
    assert r_pct.headers["X-Total-Count"] == "1"
    assert [row["id"] for row in r_pct.json()] == [promo_vanille["id"]]

    r_under = client.get("/api/promotions/admin", headers=commercial_headers, params={"q": "vanille_"})
    assert r_under.status_code == 200
    assert [row["id"] for row in r_under.json()] == [promo_vanille["id"]]

    r_desc = client.get("/api/promotions/admin", headers=commercial_headers, params={"q": "tablette"})
    assert r_desc.status_code == 200
    assert [row["id"] for row in r_desc.json()] == [promo_choco["id"]]


def test_edit_financial_fields_before_and_after_first_usage(client):
    """Autorise l'édition de code/share_token/discount_* avant usage et la bloque après usage."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id = _seed_product(client, admin_headers, "edit")
    now = datetime.now(timezone.utc)

    other = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Autre Promo",
            "code": "EXISTANT",
            "share_token": "tok-existant",
            "discount_type": "fixed",
            "discount_value": "500.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    )
    assert other.status_code == 201

    created = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Promo Editable",
            "code": "DRAFT1",
            "share_token": "tok-draft-1",
            "discount_type": "fixed",
            "discount_value": "1500.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    ).json()
    promo_id = created["id"]

    # Passage à percentage sans baisser discount_value (1500 > 100) -> 400
    assert (
        client.patch(
            f"/api/promotions/{promo_id}",
            headers=admin_headers,
            json={"discount_type": "percentage"},
        ).status_code
        == 400
    )

    # Conflits code (insensible à la casse) et share_token sur PATCH -> 409
    assert (
        client.patch(
            f"/api/promotions/{promo_id}",
            headers=admin_headers,
            json={"code": "existant"},
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/promotions/{promo_id}",
            headers=admin_headers,
            json={"share_token": "tok-existant"},
        ).status_code
        == 409
    )

    # Avant utilisation : édition complète autorisée
    edited = client.patch(
        f"/api/promotions/{promo_id}",
        headers=admin_headers,
        json={
            "code": "  final20  ",
            "share_token": "tok-final-20",
            "discount_type": "percentage",
            "discount_value": "20.00",
        },
    )
    assert edited.status_code == 200
    assert edited.json()["code"] == "FINAL20"
    assert edited.json()["share_token"] == "tok-final-20"
    assert edited.json()["discount_type"] == "percentage"
    assert Decimal(edited.json()["discount_value"]) == Decimal("20.00")

    # Utilisation sur une vraie commande client
    cust_tok = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Awa", "last_name": "Edit", "phone": "+22997950001", "password": "Password123!"},
    ).json()["access_token"]
    order = client.post(
        "/api/orders/customer",
        headers={"Authorization": f"Bearer {cust_tok}"},
        json={
            "reception_mode": "retrait",
            "promotion_code": "FINAL20",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert order.status_code == 201

    # Après utilisation : modification des champs financiers/code/token refusée (409)
    for locked_payload in (
        {"code": "NEWCODE"},
        {"share_token": "new-share-token"},
        {"discount_type": "fixed"},
        {"discount_value": "15.00"},
    ):
        assert (
            client.patch(
                f"/api/promotions/{promo_id}",
                headers=admin_headers,
                json=locked_payload,
            ).status_code
            == 409
        )

    # Mais les métadonnées non financières restent modifiables
    meta_ok = client.patch(
        f"/api/promotions/{promo_id}",
        headers=admin_headers,
        json={"name": "Promo Finale Renommee", "is_active": False},
    )
    assert meta_ok.status_code == 200
    assert meta_ok.json()["name"] == "Promo Finale Renommee"
    assert meta_ok.json()["is_active"] is False


def test_delete_promotion_and_orphan_banner_cleanup(client, tmp_path, monkeypatch):
    """Vérifie DELETE /{id}, le blocage si utilisée et le nettoyage sûr des bannières orphelines."""
    monkeypatch.setattr(settings, "R2_ENABLED", False)
    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path / "media"))
    monkeypatch.setattr(settings, "MEDIA_URL_PREFIX", "/media")

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    commercial_headers = _create_staff(client, admin_headers, "com.del@bakery.com", "Commercial Del", ["commercial"])
    prod_id = _seed_product(client, admin_headers, "del")
    now = datetime.now(timezone.utc)

    promo_dir = Path(storage_service._local_root(private=False)) / "promotions"
    promo_dir.mkdir(parents=True, exist_ok=True)
    banner_old = promo_dir / "aaaaaaaaaaaaaaaa11111111.webp"
    banner_new = promo_dir / "bbbbbbbbbbbbbbbb22222222.webp"
    banner_shared = promo_dir / "cccccccccccccccc33333333.webp"
    banner_old.write_bytes(b"RIFFold")
    banner_new.write_bytes(b"RIFFnew")
    banner_shared.write_bytes(b"RIFFshared")

    p_unused = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Promo Jetable",
            "code": "JETABLE1",
            "share_token": "tok-jetable-1",
            "image_url": "/media/promotions/aaaaaaaaaaaaaaaa11111111.webp",
            "discount_type": "fixed",
            "discount_value": "500.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=3)).isoformat(),
        },
    ).json()

    # Remplacement de bannière via PATCH -> supprime l'ancienne bannière orpheline
    patched = client.patch(
        f"/api/promotions/{p_unused['id']}",
        headers=admin_headers,
        json={"image_url": "/media/promotions/bbbbbbbbbbbbbbbb22222222.webp"},
    )
    assert patched.status_code == 200
    assert not banner_old.exists()
    assert banner_new.exists()

    # Visite de lien promotionnel + déduplication 60s sur même session
    assert client.get("/api/promotions/link/tok-jetable-1", params={"session_id": "sess-dedup"}).status_code == 200
    assert client.get("/api/promotions/link/tok-jetable-1", params={"session_id": "sess-dedup"}).status_code == 200
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        visits = list(
            db.scalars(
                select(UserBehaviorEvent).where(
                    UserBehaviorEvent.session_id == "sess-dedup",
                    UserBehaviorEvent.event_type == BehaviorEventType.PROMO_LINK_VISIT,
                )
            ).all()
        )
        assert len(visits) == 1
    finally:
        gen.close()

    # Commercial interdit de DELETE (403)
    assert client.delete(f"/api/promotions/{p_unused['id']}", headers=commercial_headers).status_code == 403

    # Admin supprime la promotion inutilisée -> 204, bannière supprimée, audit log créé, tracking mis à NULL
    del_resp = client.delete(f"/api/promotions/{p_unused['id']}", headers=admin_headers)
    assert del_resp.status_code == 204
    assert not banner_new.exists()
    assert client.get(f"/api/promotions/{p_unused['id']}", headers=admin_headers).status_code == 404

    gen2 = client.app.dependency_overrides[get_db]()
    db2 = next(gen2)
    try:
        ev = db2.scalar(select(UserBehaviorEvent).where(UserBehaviorEvent.session_id == "sess-dedup"))
        assert ev is not None
        assert ev.promotion_id is None
        audit = db2.scalar(
            select(AuditLog).where(
                AuditLog.action == "delete_promotion",
                AuditLog.entity_id == str(p_unused["id"]),
            )
        )
        assert audit is not None
    finally:
        gen2.close()

    # Bannière partagée entre deux promos : supprimer la première ne doit pas effacer le fichier
    p_share1 = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Partage 1",
            "code": "SHARE1",
            "image_url": "/media/promotions/cccccccccccccccc33333333.webp",
            "discount_type": "fixed",
            "discount_value": "500.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=3)).isoformat(),
        },
    ).json()
    p_share2 = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Partage 2",
            "code": "SHARE2",
            "image_url": "/media/promotions/cccccccccccccccc33333333.webp",
            "discount_type": "fixed",
            "discount_value": "500.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=3)).isoformat(),
        },
    ).json()

    assert client.delete(f"/api/promotions/{p_share1['id']}", headers=admin_headers).status_code == 204
    assert banner_shared.exists()

    # Promotion utilisée sur commande : DELETE refusé (409) et bannière conservée
    cust_tok = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Benoit", "last_name": "Del", "phone": "+22997950002", "password": "Password123!"},
    ).json()["access_token"]
    assert (
        client.post(
            "/api/orders/customer",
            headers={"Authorization": f"Bearer {cust_tok}"},
            json={
                "reception_mode": "retrait",
                "promotion_code": "SHARE2",
                "items": [{"product_id": prod_id, "quantity": 1}],
            },
        ).status_code
        == 201
    )
    assert client.delete(f"/api/promotions/{p_share2['id']}", headers=admin_headers).status_code == 409
    assert banner_shared.exists()


def test_promotion_stats_sql_aggregation_decimal_and_cancelled_exclusion(client):
    """Vérifie l'agrégation SQL exacte en Decimal et l'exclusion des commandes annulées/refusées."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    prod_id = _seed_product(client, admin_headers, "stats", price="10000.00", packaging_cost="2000.00")
    now = datetime.now(timezone.utc)

    promo = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Promo Stats SQL",
            "code": "STATS15",
            "discount_type": "percentage",
            "discount_value": "15.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=5)).isoformat(),
        },
    ).json()
    promo_id = promo["id"]

    # Avant toute commande : valeurs décimales nulles
    empty_stats = client.get(f"/api/promotions/{promo_id}/stats", headers=admin_headers)
    assert empty_stats.status_code == 200
    assert empty_stats.json() == {
        "promotion_id": promo_id,
        "name": "Promo Stats SQL",
        "code": "STATS15",
        "orders_count": 0,
        "total_sales": "0.00",
        "total_discount_given": "0.00",
        "estimated_gross_margin": "0.00",
    }
    assert client.get("/api/promotions/999999/stats", headers=admin_headers).status_code == 404

    cust_tok = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Celine", "last_name": "Stats", "phone": "+22997950003", "password": "Password123!"},
    ).json()["access_token"]
    cust_headers = {"Authorization": f"Bearer {cust_tok}"}

    # Commande 1 (active) : qty=2 -> subtotal=20000, discount=3000, total=17000, cost=4000, margin=13000
    o1 = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "retrait",
            "promotion_code": "STATS15",
            "items": [{"product_id": prod_id, "quantity": 2}],
        },
    ).json()

    # Commande 2 (annulée ensuite) : doit être exclue des statistiques
    o2 = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "retrait",
            "promotion_code": "STATS15",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    ).json()
    assert (
        client.patch(
            f"/api/orders/{o2['id']}/status",
            headers=admin_headers,
            json={"status": "annulee"},
        ).status_code
        == 200
    )

    # Commande 3 (active avec livraison 1500) : subtotal=10000, discount=1500, total=10000, rev_ex_del=8500, cost=2000, margin=6500
    o3 = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "livraison",
            "promotion_code": "STATS15",
            "items": [{"product_id": prod_id, "quantity": 1}],
            "delivery": {
                "recipient_name": "Celine Stats",
                "recipient_phone": "+22997950003",
                "address": "Cotonou Haie Vive",
                "fee": "1500.00",
            },
        },
    ).json()
    assert o1["id"] != o3["id"]

    stats_resp = client.get(f"/api/promotions/{promo_id}/stats", headers=admin_headers)
    assert stats_resp.status_code == 200
    body = stats_resp.json()
    assert body["orders_count"] == 2
    assert isinstance(body["total_sales"], str)
    assert isinstance(body["total_discount_given"], str)
    assert isinstance(body["estimated_gross_margin"], str)
    assert body["total_sales"] == "27000.00"
    assert body["total_discount_given"] == "4500.00"
    assert body["estimated_gross_margin"] == "19500.00"

