"""Tests d'intégrité, de robustesse et d'alignement panier du module promotions.

Couvre la normalisation des dates UTC, le rejet des valeurs null explicites,
l'unicité insensible à la casse des codes, l'intégrité du ciblage produit,
l'alignement de POST /api/promotions/validate avec la création de commande
(options, catégories inactives, plafonnement %) et les bornes PostgreSQL.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.database import get_db
from app.models import Category, DiscountType, Product, Promotion, PromotionProduct
from app.modules.promotions import service as promotion_service


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    """Authentifie un membre du personnel et retourne les en-têtes Bearer."""
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _seed_category_and_product(
    client,
    admin_headers: dict[str, str],
    suffix: str,
    price: str = "10000.00",
) -> tuple[int, int]:
    """Crée une catégorie et un produit actif pour les scénarios de test."""
    cat_resp = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": f"Cat Promo {suffix}", "slug": f"cat-promo-{suffix}"},
    )
    assert cat_resp.status_code == 201
    cat_id = cat_resp.json()["id"]

    prod_resp = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat_id,
            "name": f"Gateau Promo {suffix}",
            "slug": f"gateau-promo-{suffix}",
            "base_price": price,
        },
    )
    assert prod_resp.status_code == 201
    return cat_id, prod_resp.json()["id"]


def test_promotion_dates_normalization_and_explicit_null_rejection(client):
    """Vérifie la gestion des dates naïves/aware et le rejet des null explicites sur PATCH."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    now_aware = datetime.now(timezone.utc)
    naive_start = (now_aware - timedelta(hours=2)).replace(tzinfo=None).isoformat()
    aware_end = (now_aware + timedelta(days=2)).isoformat()

    # POST avec dates mixtes (naïve + aware) valide -> 201 (jamais 500)
    created = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "  Promo Dates Mixtes  ",
            "code": "  mixte2026  ",
            "discount_type": "fixed",
            "discount_value": "1000.00",
            "start_date": naive_start,
            "end_date": aware_end,
        },
    )
    assert created.status_code == 201
    promo = created.json()
    assert promo["name"] == "Promo Dates Mixtes"
    assert promo["code"] == "MIXTE2026"
    promo_id = promo["id"]

    # POST avec dates mixtes inversées -> 422 (jamais 500)
    bad_dates = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Dates Inversees",
            "discount_type": "fixed",
            "discount_value": "500.00",
            "start_date": aware_end,
            "end_date": naive_start,
        },
    )
    assert bad_dates.status_code == 422

    # PATCH avec end_date timezone-aware face à start_date relue de SQLite -> 200 ou 400 (jamais 500)
    patch_ok = client.patch(
        f"/api/promotions/{promo_id}",
        headers=admin_headers,
        json={"end_date": (now_aware + timedelta(days=5)).isoformat()},
    )
    assert patch_ok.status_code == 200

    patch_before_start = client.patch(
        f"/api/promotions/{promo_id}",
        headers=admin_headers,
        json={"end_date": (now_aware - timedelta(days=1)).isoformat()},
    )
    assert patch_before_start.status_code == 400

    # PATCH avec null explicite sur champs non nullables -> 422 (jamais 500)
    for field in ("name", "min_order_amount", "start_date", "end_date", "is_active", "is_public", "product_ids"):
        resp = client.patch(
            f"/api/promotions/{promo_id}",
            headers=admin_headers,
            json={field: None},
        )
        assert resp.status_code == 422, f"Le champ {field}=None aurait dû renvoyer 422"

    # PATCH autorisant l'effacement des champs optionnels nullables
    clear_opt = client.patch(
        f"/api/promotions/{promo_id}",
        headers=admin_headers,
        json={"description": None, "image_url": None, "max_uses": None},
    )
    assert clear_opt.status_code == 200
    assert clear_opt.json()["description"] is None
    assert clear_opt.json()["image_url"] is None
    assert clear_opt.json()["max_uses"] is None


def test_promotion_case_insensitive_code_uniqueness_and_target_products(client):
    """Vérifie l'unicité insensible à la casse, le ciblage produit dédupliqué et max_uses >= current_uses."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    _, prod1 = _seed_category_and_product(client, admin_headers, "tgt1")
    _, prod2 = _seed_category_and_product(client, admin_headers, "tgt2")
    now = datetime.now(timezone.utc)

    # Produit inexistant rejeté en 404 (pas 500 ni orphelin)
    orphan = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Ciblage Orphelin",
            "code": "ORPHELIN",
            "discount_type": "fixed",
            "discount_value": "500.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=2)).isoformat(),
            "product_ids": [prod1, 999999],
        },
    )
    assert orphan.status_code == 404

    # Doublons dans product_ids dédupliqués proprement
    created = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Promo Noel",
            "code": "noel2026",
            "discount_type": "fixed",
            "discount_value": "1000.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=2)).isoformat(),
            "product_ids": [prod1, prod1],
        },
    )
    assert created.status_code == 201
    promo_id = created.json()["id"]
    assert created.json()["code"] == "NOEL2026"
    assert created.json()["eligible_product_ids"] == [prod1]

    # Vérification en base qu'une seule ligne promotion_products existe
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        rows = list(db.scalars(select(PromotionProduct).where(PromotionProduct.promotion_id == promo_id)).all())
        assert len(rows) == 1
    finally:
        gen.close()

    # Doublon de code par casse différente -> 409 Conflict
    dup_case = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Doublon Casse",
            "code": "NoEl2026",
            "discount_type": "fixed",
            "discount_value": "500.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=2)).isoformat(),
        },
    )
    assert dup_case.status_code == 409

    # PATCH product_ids : rejet si produit inexistant, puis mise à jour partielle sans IntegrityError
    bad_patch_prod = client.patch(
        f"/api/promotions/{promo_id}",
        headers=admin_headers,
        json={"product_ids": [prod1, 888888]},
    )
    assert bad_patch_prod.status_code == 404

    ok_patch_prod = client.patch(
        f"/api/promotions/{promo_id}",
        headers=admin_headers,
        json={"product_ids": [prod1, prod2, prod2]},
    )
    assert ok_patch_prod.status_code == 200
    assert ok_patch_prod.json()["eligible_product_ids"] == [prod1, prod2]

    # Impossible de baisser max_uses sous current_uses
    gen2 = client.app.dependency_overrides[get_db]()
    db2 = next(gen2)
    try:
        p_obj = db2.get(Promotion, promo_id)
        assert p_obj is not None
        p_obj.current_uses = 5
        db2.commit()
    finally:
        gen2.close()

    bad_max = client.patch(
        f"/api/promotions/{promo_id}",
        headers=admin_headers,
        json={"max_uses": 3},
    )
    assert bad_max.status_code == 400

    ok_max = client.patch(
        f"/api/promotions/{promo_id}",
        headers=admin_headers,
        json={"max_uses": 5},
    )
    assert ok_max.status_code == 200
    assert ok_max.json()["max_uses"] == 5


def test_validate_promotion_aligns_with_order_options_category_case_and_cap(client):
    """Vérifie l'alignement de POST /validate avec orders/service.py sur casse, options, catégories et plafond %."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    cat_active, prod_id = _seed_category_and_product(client, admin_headers, "align", price="10000.00")
    cat_inactive, prod_inactive_cat = _seed_category_and_product(client, admin_headers, "inactcat", price="8000.00")
    assert cat_active > 0

    gen_zero = client.app.dependency_overrides[get_db]()
    db_zero = next(gen_zero)
    try:
        zero_product = Product(
            category_id=cat_active,
            name="Echantillon Offert",
            slug="echantillon-offert-promo",
            base_price=Decimal("0.00"),
            is_active=True,
            is_available=True,
        )
        db_zero.add(zero_product)
        db_zero.commit()
        db_zero.refresh(zero_product)
        prod_zero = zero_product.id
    finally:
        gen_zero.close()

    # Désactivation directe de la seconde catégorie en base (produit actif sous catégorie inactive)
    gen_cat = client.app.dependency_overrides[get_db]()
    db_cat = next(gen_cat)
    try:
        cat_obj = db_cat.get(Category, cat_inactive)
        assert cat_obj is not None
        cat_obj.is_active = False
        db_cat.commit()
    finally:
        gen_cat.close()

    # Ajout d'options sur prod_id : deux options de même type "taille", une d'un autre type "parfum", une inactive
    opt_l = client.post(
        f"/api/products/{prod_id}/options",
        headers=admin_headers,
        json={"option_type": "Taille", "name": "Grand", "price_delta": "4000.00", "is_active": True},
    ).json()["id"]
    opt_xl = client.post(
        f"/api/products/{prod_id}/options",
        headers=admin_headers,
        json={"option_type": "taille", "name": "Geant", "price_delta": "6000.00", "is_active": True},
    ).json()["id"]
    opt_choco = client.post(
        f"/api/products/{prod_id}/options",
        headers=admin_headers,
        json={"option_type": "Parfum", "name": "Chocolat", "price_delta": "1000.00", "is_active": True},
    ).json()["id"]
    opt_off = client.post(
        f"/api/products/{prod_id}/options",
        headers=admin_headers,
        json={"option_type": "Deco", "name": "Inactive", "price_delta": "500.00", "is_active": False},
    ).json()["id"]

    now = datetime.now(timezone.utc)
    promo_resp = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Promo 10%",
            "code": "GATEAU10",
            "discount_type": "percentage",
            "discount_value": "10.00",
            "min_order_amount": "14000.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=3)).isoformat(),
        },
    )
    assert promo_resp.status_code == 201

    # 1. Recherche insensible à la casse + prise en compte de option_ids dans le seuil et la remise
    # Sans option : 10000 < 14000 -> 400
    too_low = client.post(
        "/api/promotions/validate",
        json={"promotion_code": "gateau10", "items": [{"product_id": prod_id, "quantity": 1}]},
    )
    assert too_low.status_code == 400

    # Avec options Grand (+4000) + Chocolat (+1000) : subtotal = 15000 >= 14000, remise 10% = 1500
    val_ok = client.post(
        "/api/promotions/validate",
        json={
            "promotion_code": "GaTeAu10",
            "items": [{"product_id": prod_id, "quantity": 1, "option_ids": [opt_l, opt_choco]}],
        },
    )
    assert val_ok.status_code == 200
    body = val_ok.json()
    assert Decimal(body["subtotal_amount"]) == Decimal("15000.00")
    assert Decimal(body["discount_amount"]) == Decimal("1500.00")
    assert Decimal(body["total_after_discount"]) == Decimal("13500.00")

    # Comparaison directe avec la vraie création de commande client (résultats strictement identiques)
    cust_tok = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Koffi", "last_name": "Align", "phone": "+22997940001", "password": "Password123!"},
    ).json()["access_token"]
    order_resp = client.post(
        "/api/orders/customer",
        headers={"Authorization": f"Bearer {cust_tok}"},
        json={
            "reception_mode": "retrait",
            "promotion_code": "gateau10",
            "items": [{"product_id": prod_id, "quantity": 1, "option_ids": [opt_l, opt_choco]}],
        },
    )
    assert order_resp.status_code == 201
    order_body = order_resp.json()
    assert Decimal(order_body["subtotal_amount"]) == Decimal(body["subtotal_amount"])
    assert Decimal(order_body["discount_amount"]) == Decimal(body["discount_amount"])
    assert Decimal(order_body["total_amount"]) == Decimal(body["total_after_discount"])

    # Résolution /link insensible à la casse également
    link_resp = client.get("/api/promotions/link/gateau10")
    assert link_resp.status_code == 200
    assert link_resp.json()["code"] == "GATEAU10"

    # 2. Option inactive -> 400, deux options de même option_type -> 400
    assert (
        client.post(
            "/api/promotions/validate",
            json={
                "promotion_code": "GATEAU10",
                "items": [{"product_id": prod_id, "quantity": 1, "option_ids": [opt_l, opt_off]}],
            },
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/promotions/validate",
            json={
                "promotion_code": "GATEAU10",
                "items": [{"product_id": prod_id, "quantity": 1, "option_ids": [opt_l, opt_xl]}],
            },
        ).status_code
        == 400
    )

    # 3. Produit de catégorie inactive -> 404
    assert (
        client.post(
            "/api/promotions/validate",
            json={
                "promotion_code": "GATEAU10",
                "items": [{"product_id": prod_inactive_cat, "quantity": 2}],
            },
        ).status_code
        == 404
    )

    # 4. Panier sans montant éligible (> 0) -> 400 même sans min_order_amount
    zero_promo = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Promo Zero",
            "code": "ZEROOK",
            "discount_type": "fixed",
            "discount_value": "500.00",
            "min_order_amount": "0.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=3)).isoformat(),
        },
    )
    assert zero_promo.status_code == 201
    assert (
        client.post(
            "/api/promotions/validate",
            json={"promotion_code": "ZEROOK", "items": [{"product_id": prod_zero, "quantity": 1}]},
        ).status_code
        == 400
    )

    # 5. Remise pourcentage héritée > 100 % plafonnée au sous-total éligible
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        db.add(
            Promotion(
                name="Legacy Over 100",
                code="LEGACY150",
                discount_type=DiscountType.PERCENTAGE,
                discount_value=Decimal("150.00"),
                min_order_amount=Decimal("0.00"),
                start_date=now - timedelta(hours=1),
                end_date=now + timedelta(days=2),
                is_active=True,
                is_public=False,
            )
        )
        db.commit()
    finally:
        gen.close()

    capped = client.post(
        "/api/promotions/validate",
        json={"promotion_code": "legacy150", "items": [{"product_id": prod_id, "quantity": 1}]},
    )
    assert capped.status_code == 200
    assert Decimal(capped.json()["discount_amount"]) == Decimal("10000.00")
    assert Decimal(capped.json()["total_after_discount"]) == Decimal("0.00")


def test_promotion_postgresql_bounds_and_input_validation(client):
    """Vérifie le rejet en 422 des entrées hors bornes PostgreSQL et des chaînes blanches."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    _, prod_id = _seed_category_and_product(client, admin_headers, "pgb")
    now = datetime.now(timezone.utc)
    base_payload = {
        "name": "Promo Valide",
        "code": "PGOK",
        "discount_type": "fixed",
        "discount_value": "500.00",
        "start_date": (now - timedelta(hours=1)).isoformat(),
        "end_date": (now + timedelta(days=2)).isoformat(),
    }

    # Pagination hors bornes -> 422
    assert client.get("/api/promotions?skip=-1").status_code == 422
    assert client.get("/api/promotions?limit=0").status_code == 422
    assert client.get("/api/promotions?limit=201").status_code == 422
    assert client.get("/api/promotions/admin?skip=-1", headers=admin_headers).status_code == 422

    # Champs hors bornes PostgreSQL sur POST -> 422
    invalid_variants = [
        {**base_payload, "name": "   "},
        {**base_payload, "code": "A" * 51},
        {**base_payload, "image_url": "https://cdn.example.com/" + ("a" * 500)},
        {**base_payload, "discount_value": "999999999999.00"},
        {**base_payload, "min_order_amount": "999999999999.00"},
        {**base_payload, "max_uses": 1000001},
        {**base_payload, "product_ids": [0]},
    ]
    for variant in invalid_variants:
        assert client.post("/api/promotions", headers=admin_headers, json=variant).status_code == 422

    # Création valide puis PATCH avec nom vide -> 422
    created = client.post("/api/promotions", headers=admin_headers, json=base_payload)
    assert created.status_code == 201
    promo_id = created.json()["id"]
    assert client.patch(f"/api/promotions/{promo_id}", headers=admin_headers, json={"name": ""}).status_code == 422
    assert client.patch(f"/api/promotions/{promo_id}", headers=admin_headers, json={"name": "  "}).status_code == 422

    # Validation panier avec quantity > 500 ou > 50 lignes -> 422
    assert (
        client.post(
            "/api/promotions/validate",
            json={"promotion_code": "PGOK", "items": [{"product_id": prod_id, "quantity": 501}]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/promotions/validate",
            json={
                "promotion_code": "PGOK",
                "items": [{"product_id": prod_id, "quantity": 1} for _ in range(51)],
            },
        ).status_code
        == 422
    )


def test_promotion_edge_cases_cleanup_filters_and_conflict_handling(client, monkeypatch):
    """Couvre les cas limites des schémas, filtres admin, quotas, ciblage et IntegrityError."""
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    _, prod1 = _seed_category_and_product(client, admin_headers, "edge1")
    _, prod2 = _seed_category_and_product(client, admin_headers, "edge2")
    now = datetime.now(timezone.utc)

    # Création avec code/share_token/description blancs -> nettoyés en None + token auto-généré
    created = client.post(
        "/api/promotions",
        headers=admin_headers,
        json={
            "name": "Offre Sans Code",
            "code": "   ",
            "share_token": "   ",
            "description": "   ",
            "discount_type": "fixed",
            "discount_value": "500.00",
            "start_date": (now - timedelta(hours=1)).isoformat(),
            "end_date": (now + timedelta(days=3)).isoformat(),
            "max_uses": 1,
            "product_ids": [prod1],
        },
    )
    assert created.status_code == 201
    promo = created.json()
    promo_id = promo["id"]
    assert promo["code"] is None
    assert promo["description"] is None
    assert promo["share_token"] is not None

    # share_token trop court sur POST (422) et doublon de share_token (409)
    assert (
        client.post(
            "/api/promotions",
            headers=admin_headers,
            json={
                "name": "Token Court",
                "share_token": "abc",
                "discount_type": "fixed",
                "discount_value": "500.00",
                "start_date": (now - timedelta(hours=1)).isoformat(),
                "end_date": (now + timedelta(days=2)).isoformat(),
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/promotions",
            headers=admin_headers,
            json={
                "name": "Token Doublon",
                "share_token": promo["share_token"],
                "discount_type": "fixed",
                "discount_value": "500.00",
                "start_date": (now - timedelta(hours=1)).isoformat(),
                "end_date": (now + timedelta(days=2)).isoformat(),
            },
        ).status_code
        == 409
    )

    # PATCH cas limites schémas : code/share_token/description blancs ou invalides, dates inversées, % > 100
    assert (
        client.patch(
            f"/api/promotions/{promo_id}",
            headers=admin_headers,
            json={"share_token": "ab"},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/api/promotions/{promo_id}",
            headers=admin_headers,
            json={
                "start_date": (now + timedelta(days=5)).isoformat(),
                "end_date": (now + timedelta(days=2)).isoformat(),
            },
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/api/promotions/{promo_id}",
            headers=admin_headers,
            json={"discount_type": "percentage", "discount_value": "120.00"},
        ).status_code
        == 422
    )
    # Effacer simultanément code et share_token est refusé (400 : au moins un identifiant requis)
    assert (
        client.patch(
            f"/api/promotions/{promo_id}",
            headers=admin_headers,
            json={"code": "   ", "share_token": "   "},
        ).status_code
        == 400
    )

    # Effacer le code seul (share_token conservé) puis remettre un code et effacer share_token fonctionne
    patch_blank_code = client.patch(
        f"/api/promotions/{promo_id}",
        headers=admin_headers,
        json={"code": "   ", "description": "  Offre nettoyee  "},
    )
    assert patch_blank_code.status_code == 200
    assert patch_blank_code.json()["code"] is None
    assert patch_blank_code.json()["share_token"] is not None
    assert patch_blank_code.json()["description"] == "Offre nettoyee"

    # Remettre un code et retirer share_token : valide car code est présent
    patch_code_only = client.patch(
        f"/api/promotions/{promo_id}",
        headers=admin_headers,
        json={"code": "EDGEONLY", "share_token": "   "},
    )
    assert patch_code_only.status_code == 200
    assert patch_code_only.json()["code"] == "EDGEONLY"
    assert patch_code_only.json()["share_token"] is None

    # Path token_or_code > 64 caractères rejeté en 422
    assert client.get("/api/promotions/link/" + ("A" * 65)).status_code == 422

    # Mise à jour et suppression sur promotion inexistante -> 404
    assert client.patch("/api/promotions/999999", headers=admin_headers, json={"name": "Inexistante"}).status_code == 404
    assert client.delete("/api/promotions/999999", headers=admin_headers).status_code == 404

    # Module promotions désactivé : routes promo en 404 et assistant client sans fuite de promo
    monkeypatch.setattr(settings, "DISABLED_MODULES", "promotions")
    assert client.get("/api/promotions").status_code == 404
    ast_disabled = client.post("/api/assistant/customer", json={"question": "Avez-vous des promotions en cours ?"})
    assert ast_disabled.status_code == 200
    assert ast_disabled.json()["data"]["promotions"] == []
    monkeypatch.setattr(settings, "DISABLED_MODULES", "")

    # Filtre /admin?active_only=true
    adm_active = client.get("/api/promotions/admin", headers=admin_headers, params={"active_only": "true"})
    assert adm_active.status_code == 200
    assert any(row["id"] == promo_id for row in adm_active.json())

    # /validate sans code ni token -> 400
    assert (
        client.post(
            "/api/promotions/validate",
            json={"promotion_code": "   ", "items": [{"product_id": prod1, "quantity": 1}]},
        ).status_code
        == 400
    )

    # /validate sur produit non éligible au ciblage -> 400
    assert (
        client.post(
            "/api/promotions/validate",
            json={"promotion_code": "EDGEONLY", "items": [{"product_id": prod2, "quantity": 1}]},
        ).status_code
        == 400
    )

    # /validate lorsque max_uses est atteint -> 400
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        p_obj = db.get(Promotion, promo_id)
        assert p_obj is not None
        p_obj.current_uses = 1
        db.commit()
    finally:
        gen.close()
    assert (
        client.post(
            "/api/promotions/validate",
            json={"promotion_code": "EDGEONLY", "items": [{"product_id": prod1, "quantity": 1}]},
        ).status_code
        == 400
    )

    # Utilitaires internes : _to_money(None) et garde-fous d'extraction d'URL bannière
    assert promotion_service._to_money(None) == Decimal("0.00")
    assert promotion_service.extract_managed_promotion_image_filename(None) is None
    assert promotion_service.extract_managed_promotion_image_filename("https://cdn.example.com/banner.webp") is None
    assert promotion_service.extract_managed_promotion_image_filename("/media/products/aaaaaaaaaaaaaaaa.webp") is None
    assert promotion_service.extract_managed_promotion_image_filename("/media/promotions/not-valid-hex.webp") is None

    # Capture IntegrityError -> 409 sur create_promotion et update_promotion
    gen2 = client.app.dependency_overrides[get_db]()
    db2 = next(gen2)
    try:
        assert promotion_service.cleanup_unreferenced_promotion_image(db2, None) is False

        def _raise_integrity(*args, **kwargs):
            raise IntegrityError("INSERT", {}, Exception("unique violation"))

        monkeypatch.setattr(db2, "commit", _raise_integrity)
        from app.modules.promotions.schemas import PromotionCreate, PromotionUpdate

        with pytest.raises(HTTPException) as exc_create:
            promotion_service.create_promotion(
                db2,
                PromotionCreate(
                    name="Conflit Create",
                    code="CONFLIT1",
                    discount_type=DiscountType.FIXED,
                    discount_value=Decimal("500.00"),
                    start_date=now - timedelta(hours=1),
                    end_date=now + timedelta(days=1),
                ),
                admin_user_id=1,
            )
        assert exc_create.value.status_code == 409

        with pytest.raises(HTTPException) as exc_update:
            promotion_service.update_promotion(
                db2,
                promo_id,
                PromotionUpdate(name="Conflit Update"),
                admin_user_id=1,
            )
        assert exc_update.value.status_code == 409
    finally:
        gen2.close()

