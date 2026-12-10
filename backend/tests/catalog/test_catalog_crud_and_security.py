"""Tests complets CRUD, sécurité, RBAC et médias du module catalog."""

from io import BytesIO

from PIL import Image

from app.core import storage_service
from app.core.config import settings


def _login(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _make_png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (100, 100), color=(180, 90, 60)).save(buf, format="PNG")
    return buf.getvalue()


def test_catalog_categories_uniqueness_slug_and_soft_delete(client):
    """Vérifie l'unicité nom/slug, la validation slug et le soft delete sécurisé des catégories."""
    admin = _login(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Slug invalide refusé (422)
    bad_slug = client.post("/api/categories", headers=admin, json={"name": "Bad", "slug": "bad slug!"})
    assert bad_slug.status_code == 422

    # Création valide + doublon de nom insensible à la casse -> 409 (et non 500)
    c1 = client.post("/api/categories", headers=admin, json={"name": "Entremets", "slug": "entremets"})
    assert c1.status_code == 201
    c1_id = c1.json()["id"]

    dup_name = client.post("/api/categories", headers=admin, json={"name": "entremets", "slug": "entremets-2"})
    assert dup_name.status_code == 409

    c2 = client.post("/api/categories", headers=admin, json={"name": "Viennoiseries", "slug": "viennoiseries"})
    assert c2.status_code == 201
    c2_id = c2.json()["id"]

    # Renommage en doublon -> 409
    upd_dup = client.patch(f"/api/categories/{c2_id}", headers=admin, json={"name": "ENTREMETS"})
    assert upd_dup.status_code == 409

    # Création d'un produit actif dans c1 -> suppression catégorie bloquée (409)
    p = client.post(
        "/api/products",
        headers=admin,
        json={"category_id": c1_id, "name": "Royal", "slug": "royal", "base_price": "15000.00"},
    )
    assert p.status_code == 201
    p_id = p.json()["id"]
    assert client.delete(f"/api/categories/{c1_id}", headers=admin).status_code == 409

    # Après soft delete du produit, la catégorie peut être désactivée (204)
    assert client.delete(f"/api/products/{p_id}", headers=admin).status_code == 204
    assert client.delete(f"/api/categories/{c1_id}", headers=admin).status_code == 204


def test_catalog_public_hides_cost_and_inactive_options_and_supports_slug_search_sort(client):
    """Vérifie la confidentialité de packaging_cost, le filtrage options, by-slug, recherche, tri et CRUD options."""
    admin = _login(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    cat_id = client.post("/api/categories", headers=admin, json={"name": "Tartes", "slug": "tartes"}).json()["id"]

    # Option à prix négatif refusée (422)
    neg_opt = client.post(
        "/api/products",
        headers=admin,
        json={
            "category_id": cat_id,
            "name": "Tarte Test",
            "slug": "tarte-test",
            "base_price": "5000.00",
            "options": [{"option_type": "taille", "name": "Bad", "price_delta": "-100.00"}],
        },
    )
    assert neg_opt.status_code == 422

    # Création de 2 produits avec packaging_cost interne et options
    p1 = client.post(
        "/api/products",
        headers=admin,
        json={
            "category_id": cat_id,
            "name": "Tarte Citron",
            "slug": "tarte-citron",
            "description": "Meringue italienne et citron vert",
            "base_price": "8000.00",
            "packaging_cost": "750.00",
            "options": [
                {"option_type": "taille", "name": "6 parts", "price_delta": "0.00", "is_active": True},
                {"option_type": "taille", "name": "Archive", "price_delta": "2000.00", "is_active": False},
            ],
        },
    )
    assert p1.status_code == 201
    assert p1.json()["packaging_cost"] == "750.00"
    p1_id = p1.json()["id"]
    opt_id = p1.json()["options"][0]["id"]

    client.post(
        "/api/products",
        headers=admin,
        json={"category_id": cat_id, "name": "Tarte Fraise", "slug": "tarte-fraise", "base_price": "12000.00"},
    )

    # API publique : packaging_cost absent, seules les options actives visibles
    pub = client.get(f"/api/products/{p1_id}").json()
    assert "packaging_cost" not in pub
    assert len(pub["options"]) == 1
    assert pub["options"][0]["name"] == "6 parts"

    # Consultation par slug
    by_slug = client.get("/api/products/by-slug/tarte-citron")
    assert by_slug.status_code == 200
    assert by_slug.json()["id"] == p1_id

    # Recherche dans description + tri par prix décroissant
    search_desc = client.get("/api/products?q=meringue").json()
    assert [p["id"] for p in search_desc] == [p1_id]

    sorted_desc = client.get("/api/products?sort_by=price_desc").json()
    assert [p["slug"] for p in sorted_desc] == ["tarte-fraise", "tarte-citron"]

    # Mise à jour category_id inexistant -> 404 (et non 500)
    bad_cat = client.patch(f"/api/products/{p1_id}", headers=admin, json={"category_id": 99999})
    assert bad_cat.status_code == 404

    # CRUD complet sur ProductOption (PATCH + DELETE)
    upd_opt = client.patch(
        f"/api/products/{p1_id}/options/{opt_id}",
        headers=admin,
        json={"name": "8 parts", "price_delta": "1500.00"},
    )
    assert upd_opt.status_code == 200
    assert upd_opt.json()["name"] == "8 parts"
    assert client.delete(f"/api/products/{p1_id}/options/{opt_id}", headers=admin).status_code == 204

    # Soft delete + include_inactive (ignoré pour public, visible pour admin)
    assert client.delete(f"/api/products/{p1_id}", headers=admin).status_code == 204
    pub_list = client.get("/api/products?include_inactive=true").json()
    assert all(p["id"] != p1_id for p in pub_list)
    admin_list = client.get("/api/products?include_inactive=true", headers=admin).json()
    assert any(p["id"] == p1_id for p in admin_list)


def test_catalog_private_media_rbac_and_orphan_image_cleanup(client, tmp_path, monkeypatch):
    """Vérifie le RBAC par préfixe sur /api/media/private et le nettoyage de product.image_url sur DELETE."""
    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    admin = _login(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Création d'un compte livreur
    liv_resp = client.post(
        "/api/users",
        headers=admin,
        json={
            "full_name": "Livreur RBAC",
            "email": "livreur.media@bakery-atelier.com",
            "phone": "+22997009911",
            "password": "Password123!",
            "role_codes": ["livreur"],
        },
    )
    assert liv_resp.status_code == 201
    livreur = _login(client, "livreur.media@bakery-atelier.com", "Password123!")

    # Stockage d'une facture privée et d'une preuve livraison privée
    storage_service.upload_bytes(b"%PDF-1.4", key="invoices/2026/CMD-1.pdf", content_type="application/pdf", private=True)
    storage_service.upload_bytes(_make_png(), key="proofs/proof1.png", content_type="image/png", private=True)

    # Le livreur peut lire proofs/ mais PAS invoices/ (403)
    assert client.get("/api/media/private/proofs/proof1.png", headers=livreur).status_code == 200
    assert client.get("/api/media/private/invoices/2026/CMD-1.pdf", headers=livreur).status_code == 403
    assert client.get("/api/media/private/invoices/2026/CMD-1.pdf", headers=admin).status_code == 200

    # Suppression d'une photo produit -> nettoie automatiquement product.image_url
    cat_id = client.post("/api/categories", headers=admin, json={"name": "Cakes", "slug": "cakes"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin,
        json={"category_id": cat_id, "name": "Cake Vanille", "slug": "cake-vanille", "base_price": "6000.00"},
    ).json()["id"]
    up = client.post(
        f"/api/media/products/{prod_id}/image",
        headers=admin,
        files={"file": ("cake.png", _make_png(), "image/png")},
    )
    assert up.status_code == 201
    filename = up.json()["filename"]
    assert client.get(f"/api/products/{prod_id}").json()["image_url"] is not None

    assert client.delete(f"/api/media/products/{filename}", headers=admin).status_code == 204
    assert client.get(f"/api/products/{prod_id}").json()["image_url"] is None
