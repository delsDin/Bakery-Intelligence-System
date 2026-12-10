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


def test_catalog_admin_read_and_optional_multi_images(client, tmp_path, monkeypatch):
    """Vérifie la lecture admin complète (packaging_cost + options inactives) et le multi-photos optionnel."""
    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    admin = _login(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    cat_id = client.post("/api/categories", headers=admin, json={"name": "Brioches", "slug": "brioches"}).json()["id"]

    # Produit créé avec 0 photo (valide : multi-photos strictement optionnel) et 1 option inactive
    prod_resp = client.post(
        "/api/products",
        headers=admin,
        json={
            "category_id": cat_id,
            "name": "Brioche Royale",
            "slug": "brioche-royale",
            "base_price": "4500.00",
            "packaging_cost": "350.00",
            "options": [
                {"option_type": "parfum", "name": "Vanille", "price_delta": "0.00", "is_active": True},
                {"option_type": "parfum", "name": "Ancien parfum", "price_delta": "500.00", "is_active": False},
            ],
        },
    )
    assert prod_resp.status_code == 201
    prod_id = prod_resp.json()["id"]
    assert prod_resp.json()["images"] == []

    # 1. Accès refusé sans auth sur /api/catalog/admin/products
    assert client.get(f"/api/catalog/admin/products/{prod_id}").status_code == 401

    # 2. Lecture admin complète : inclut packaging_cost ET les 2 options (active + inactive)
    admin_detail = client.get(f"/api/catalog/admin/products/{prod_id}", headers=admin)
    assert admin_detail.status_code == 200
    assert admin_detail.json()["packaging_cost"] == "350.00"
    assert len(admin_detail.json()["options"]) == 2

    # 3. Ajout de 2 photos sur le produit -> la 1re devient principale automatiquement
    img1 = client.post(
        f"/api/media/products/{prod_id}/images?alt_text=Vue%20face",
        headers=admin,
        files={"file": ("b1.png", _make_png(), "image/png")},
    )
    assert img1.status_code == 201
    assert img1.json()["is_primary"] is True
    img1_id = img1.json()["id"]
    img1_url = img1.json()["url"]

    img2 = client.post(
        f"/api/media/products/{prod_id}/images?alt_text=Vue%20coupe&display_order=1",
        headers=admin,
        files={"file": ("b2.png", _make_png(), "image/png")},
    )
    assert img2.status_code == 201
    assert img2.json()["is_primary"] is False
    img2_id = img2.json()["id"]
    img2_url = img2.json()["url"]

    # product.image_url synchronisé sur img1, et les 2 photos visibles sur le produit public + admin
    pub = client.get(f"/api/products/{prod_id}").json()
    assert pub["image_url"] == img1_url
    assert len(pub["images"]) == 2

    # 4. Promotion de img2 en principale via PATCH -> synchronise product.image_url
    promo = client.patch(
        f"/api/media/products/{prod_id}/images/{img2_id}",
        headers=admin,
        json={"is_primary": True},
    )
    assert promo.status_code == 200
    assert promo.json()["is_primary"] is True
    assert client.get(f"/api/products/{prod_id}").json()["image_url"] == img2_url

    # 5. Suppression de img2 (principale) -> img1 redevient automatiquement principale !
    assert client.delete(f"/api/media/products/{prod_id}/images/{img2_id}", headers=admin).status_code == 204
    after_del = client.get(f"/api/products/{prod_id}").json()
    assert after_del["image_url"] == img1_url
    assert len(after_del["images"]) == 1
    assert after_del["images"][0]["id"] == img1_id
    assert after_del["images"][0]["is_primary"] is True

    # 6. Même après soft delete du produit, l'admin peut encore le lire sur /api/catalog/admin/products/{id}
    assert client.delete(f"/api/products/{prod_id}", headers=admin).status_code == 204
    assert client.get(f"/api/products/{prod_id}").status_code == 404
    admin_inactive = client.get(f"/api/catalog/admin/products/{prod_id}", headers=admin)
    assert admin_inactive.status_code == 200
    assert admin_inactive.json()["is_active"] is False


def test_catalog_stabilization_nulls_pagination_and_single_multi_sync(client, tmp_path, monkeypatch):
    """Vérifie le rejet des null explicites, bornes skip/limit, espaces vides et synchro single/multi images."""
    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    admin = _login(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # 1. Pagination négative -> 422 (et non 500 PostgreSQL)
    assert client.get("/api/categories?skip=-1").status_code == 422
    assert client.get("/api/products?limit=0").status_code == 422
    assert client.get("/api/media/gallery?skip=-2").status_code == 422

    # 2. Chaîne uniquement d'espaces refusée (422) + folder=proofs bloqué sur /api/media/upload (400)
    assert client.post("/api/categories", headers=admin, json={"name": "   ", "slug": "espaces"}).status_code == 422
    proof_via_upload = client.post(
        "/api/media/upload?folder=proofs",
        headers=admin,
        files={"file": ("p.png", _make_png(), "image/png")},
    )
    assert proof_via_upload.status_code == 400

    # 3. Null explicite sur champs NOT NULL dans PATCH -> 422 (et non 500 IntegrityError)
    cat_id = client.post("/api/categories", headers=admin, json={"name": "Macarons", "slug": "macarons"}).json()["id"]
    assert client.patch(f"/api/categories/{cat_id}", headers=admin, json={"name": None}).status_code == 422
    prod_id = client.post(
        "/api/products",
        headers=admin,
        json={"category_id": cat_id, "name": "Macaron Pistache", "slug": "macaron-pistache", "base_price": "1500.00"},
    ).json()["id"]
    assert client.patch(f"/api/products/{prod_id}", headers=admin, json={"base_price": None}).status_code == 422

    # 4. Synchro stricte entre POST /image (single) et product_images (multi)
    single1 = client.post(
        f"/api/media/products/{prod_id}/image",
        headers=admin,
        files={"file": ("m1.png", _make_png(), "image/png")},
    )
    assert single1.status_code == 201
    u1 = single1.json()["url"]
    p_after_1 = client.get(f"/api/products/{prod_id}").json()
    assert p_after_1["image_url"] == u1
    assert len(p_after_1["images"]) == 1
    assert p_after_1["images"][0]["url"] == u1

    # Remplacement via POST /image -> met à jour la ligne ProductImage au lieu de laisser un lien 404
    single2 = client.post(
        f"/api/media/products/{prod_id}/image",
        headers=admin,
        files={"file": ("m2.png", _make_png(), "image/png")},
    )
    assert single2.status_code == 201
    u2 = single2.json()["url"]
    p_after_2 = client.get(f"/api/products/{prod_id}").json()
    assert p_after_2["image_url"] == u2
    assert len(p_after_2["images"]) == 1
    assert p_after_2["images"][0]["url"] == u2
    img_id = p_after_2["images"][0]["id"]

    # Null explicite sur PATCH ProductImage -> 422
    assert client.patch(
        f"/api/media/products/{prod_id}/images/{img_id}",
        headers=admin,
        json={"display_order": None},
    ).status_code == 422


def test_catalog_routes_filters_sorting_admin_list_options_and_404s(client, tmp_path, monkeypatch):
    """Couvre les filtres, tris, listes admin/catégories, CRUD options, recommandations et erreurs 404/409."""
    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    admin = _login(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Catégories : liste, mise à jour réussie, doublon slug, 404
    c1_id = client.post("/api/categories", headers=admin, json={"name": "Choux", "slug": "choux"}).json()["id"]
    assert client.post("/api/categories", headers=admin, json={"name": "Autre", "slug": "choux"}).status_code == 409
    assert client.patch("/api/categories/99999", headers=admin, json={"name": "XY"}).status_code == 404
    assert client.delete("/api/categories/99999", headers=admin).status_code == 404
    upd_c = client.patch(f"/api/categories/{c1_id}", headers=admin, json={"name": "Choux Crème", "is_active": True})
    assert upd_c.status_code == 200
    assert len(client.get("/api/categories?active_only=true").json()) >= 1
    assert len(client.get("/api/categories?active_only=false").json()) >= 1

    # Produits : 404 catégorie, doublon slug, filtres et tous les tris
    assert (
        client.post(
            "/api/products",
            headers=admin,
            json={"category_id": 99999, "name": "Invalide", "slug": "invalide", "base_price": "1000.00"},
        ).status_code
        == 404
    )
    p1_id = client.post(
        "/api/products",
        headers=admin,
        json={
            "category_id": c1_id,
            "name": "Chou Vanille",
            "slug": "chou-vanille",
            "base_price": "2000.00",
            "is_featured": True,
            "is_new": True,
        },
    ).json()["id"]
    assert (
        client.post(
            "/api/products",
            headers=admin,
            json={"category_id": c1_id, "name": "Doublon", "slug": "chou-vanille", "base_price": "2000.00"},
        ).status_code
        == 409
    )
    client.post(
        "/api/products",
        headers=admin,
        json={"category_id": c1_id, "name": "Chou Chocolat", "slug": "chou-chocolat", "base_price": "3000.00"},
    )

    assert len(client.get(f"/api/products?category_id={c1_id}&featured=true&is_new=true").json()) == 1
    for sort_key in ("price_asc", "price_desc", "name_asc", "featured", "newest"):
        assert client.get(f"/api/products?sort_by={sort_key}").status_code == 200
        assert client.get(
            f"/api/catalog/admin/products?category_id={c1_id}&include_inactive=false&q=chou&sort_by={sort_key}",
            headers=admin,
        ).status_code == 200

    assert client.get("/api/products/by-slug/slug-inexistant").status_code == 404
    assert client.get("/api/products/99999").status_code == 404
    assert client.get("/api/catalog/admin/products/99999", headers=admin).status_code == 404
    assert client.patch("/api/products/99999", headers=admin, json={"name": "Nope"}).status_code == 404
    assert client.delete("/api/products/99999", headers=admin).status_code == 404
    assert client.get(f"/api/products/{p1_id}/recommendations").status_code == 200

    # Nettoyage ancienne image lors d'un remplacement via PATCH /api/products/{id}
    up = client.post(
        f"/api/media/products/{p1_id}/image",
        headers=admin,
        files={"file": ("c.png", _make_png(), "image/png")},
    )
    assert up.status_code == 201
    assert client.patch(f"/api/products/{p1_id}", headers=admin, json={"image_url": None}).status_code == 200

    # Options produit : POST + 404 sur produit/option inexistants
    opt_resp = client.post(
        f"/api/products/{p1_id}/options",
        headers=admin,
        json={"option_type": "garniture", "name": "Crème pâtissière", "price_delta": "500.00"},
    )
    assert opt_resp.status_code == 201
    assert (
        client.post(
            "/api/products/99999/options",
            headers=admin,
            json={"option_type": "taille", "name": "XL", "price_delta": "0.00"},
        ).status_code
        == 404
    )
    assert client.patch(f"/api/products/{p1_id}/options/99999", headers=admin, json={"name": "X"}).status_code == 404
    assert client.delete(f"/api/products/{p1_id}/options/99999", headers=admin).status_code == 404


def test_catalog_media_delivery_proof_r2_gallery_and_edge_cases(client, tmp_path, monkeypatch):
    """Couvre delivery-proof, erreurs 400/404 médias, is_primary=False, DecompressionBomb et galerie R2."""
    from datetime import datetime, timezone

    from app.modules.catalog import service as media_service

    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    admin = _login(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # 1. Preuve de livraison (/api/media/delivery-proof) -> stockée en privé même en mode local
    proof = client.post(
        "/api/media/delivery-proof",
        headers=admin,
        files={"file": ("proof.png", _make_png(), "image/png")},
    )
    assert proof.status_code == 201
    assert proof.json()["folder"] == "proofs"
    assert proof.json()["url"].startswith("/api/media/private/proofs/")
    assert client.get(proof.json()["url"]).status_code == 401
    assert client.get(proof.json()["url"], headers=admin).status_code == 200

    # 2. Fichier vide (400) + DecompressionBombError (400) + 404 produits/images
    empty = client.post("/api/media/upload?folder=gallery", headers=admin, files={"file": ("e.png", b"", "image/png")})
    assert empty.status_code == 400

    monkeypatch.setattr(media_service, "MAX_IMAGE_PIXELS", 50)
    bomb = client.post(
        "/api/media/upload?folder=gallery",
        headers=admin,
        files={"file": ("big.png", _make_png(), "image/png")},
    )
    assert bomb.status_code == 400
    monkeypatch.setattr(media_service, "MAX_IMAGE_PIXELS", 25_000_000)

    assert (
        client.post(
            "/api/media/products/99999/image",
            headers=admin,
            files={"file": ("x.png", _make_png(), "image/png")},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/media/products/99999/images",
            headers=admin,
            files={"file": ("x.png", _make_png(), "image/png")},
        ).status_code
        == 404
    )
    assert client.patch("/api/media/products/99999/images/1", headers=admin, json={"alt_text": "x"}).status_code == 404
    assert client.delete("/api/media/products/99999/images/1", headers=admin).status_code == 404
    assert client.delete("/api/media/gallery/invalid.txt", headers=admin).status_code == 400
    assert client.delete("/api/media/gallery/aaaaaaaaaaaaaaaaaaaaaaaa.webp", headers=admin).status_code == 404
    assert client.get("/api/media/private/forbidden_dir/x.png", headers=admin).status_code == 403
    assert client.get("/api/media/private/proofs/inexistant.png", headers=admin).status_code == 404

    # 3. PATCH is_primary=False sur unique photo + alt_text espaces -> None
    cat_id = client.post("/api/categories", headers=admin, json={"name": "Sablés", "slug": "sables"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin,
        json={"category_id": cat_id, "name": "Sablé Beurre", "slug": "sable-beurre", "base_price": "2500.00"},
    ).json()["id"]
    img = client.post(
        f"/api/media/products/{prod_id}/images",
        headers=admin,
        files={"file": ("s1.png", _make_png(), "image/png")},
    ).json()
    upd = client.patch(
        f"/api/media/products/{prod_id}/images/{img['id']}",
        headers=admin,
        json={"is_primary": False, "alt_text": "   "},
    )
    assert upd.status_code == 200
    assert upd.json()["alt_text"] is None

    # 4. Galerie en mode R2 (list_objects_meta avec vraie taille et tri chronologique)
    monkeypatch.setattr(storage_service, "is_r2_configured", lambda: True)
    monkeypatch.setattr(settings, "R2_PUBLIC_BASE_URL", "https://pub-cov.r2.dev")
    monkeypatch.setattr(
        storage_service,
        "list_objects_meta",
        lambda prefix, private=False: [
            {
                "key": "gallery/aaaaaaaaaaaaaaaaaaaaaaaa.webp",
                "size_bytes": 4321,
                "last_modified": datetime.now(timezone.utc).timestamp(),
            }
        ],
    )
    r2_gallery = client.get("/api/media/gallery")
    assert r2_gallery.status_code == 200
    assert r2_gallery.json()[0]["size_bytes"] == 4321
    assert r2_gallery.json()[0]["url"] == "https://pub-cov.r2.dev/gallery/aaaaaaaaaaaaaaaaaaaaaaaa.webp"


def test_pr_review_second_round_fixes(client, monkeypatch, tmp_path):
    """Vérifie les 5 correctifs de la 2e passe de revue PR #1 (favoris, rétention, PATCH image_url, R2 head_object)."""
    import os
    from datetime import datetime, timedelta, timezone
    from app.core import retention, storage_service
    from app.core.config import settings

    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    monkeypatch.setattr(storage_service, "is_r2_configured", lambda: False)
    admin = _login(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # 1. GET /api/engagement/favorites ne doit pas exposer packaging_cost ni les options inactives
    cat_id = client.post("/api/categories", headers=admin, json={"name": "Favoris Test", "slug": "favoris-test"}).json()["id"]
    prod = client.post(
        "/api/products",
        headers=admin,
        json={
            "category_id": cat_id,
            "name": "Éclair Pistache",
            "slug": "eclair-pistache",
            "base_price": "3500.00",
            "packaging_cost": "750.00",
        },
    ).json()
    prod_id = prod["id"]
    client.post(
        f"/api/products/{prod_id}/options",
        headers=admin,
        json={"option_type": "taille", "name": "Standard", "price_delta": "0.00", "is_active": True},
    )
    client.post(
        f"/api/products/{prod_id}/options",
        headers=admin,
        json={"option_type": "taille", "name": "Archive", "price_delta": "500.00", "is_active": False},
    )
    reg = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Client",
            "last_name": "Fav",
            "phone": "+22997009911",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    assert client.post(f"/api/engagement/favorites/{prod_id}", headers=cust_headers).status_code == 201
    favs = client.get("/api/engagement/favorites", headers=cust_headers)
    assert favs.status_code == 200
    assert len(favs.json()) == 1
    fav_item = favs.json()[0]
    assert "packaging_cost" not in fav_item
    assert [opt["name"] for opt in fav_item["options"]] == ["Standard"]

    # 2. Rétention locale des preuves de livraison dans <MEDIA_DIR>_private/proofs
    priv_proofs_dir = storage_service._local_root(private=True) / "proofs"
    priv_proofs_dir.mkdir(parents=True, exist_ok=True)
    old_proof = priv_proofs_dir / "aaaaaaaaaaaaaaaaaaaaaaaa.webp"
    old_proof.write_bytes(b"RIFFold")
    old_ts = (datetime.now(timezone.utc) - timedelta(days=120)).timestamp()
    os.utime(old_proof, (old_ts, old_ts))
    removed = retention._cleanup_expired_delivery_proofs(
        datetime.now(timezone.utc) - timedelta(days=30),
        dry_run=False,
    )
    assert removed == 1
    assert not old_proof.exists()

    # 3. PATCH /api/products/{id} synchronise product_images lors du remplacement et du retrait de image_url
    up = client.post(
        f"/api/media/products/{prod_id}/image",
        headers=admin,
        files={"file": ("p1.png", _make_png(), "image/png")},
    )
    assert up.status_code == 201
    old_url = up.json()["url"]
    old_file = tmp_path / "products" / old_url.rsplit("/", 1)[-1]
    assert old_file.exists()

    # Remplacement de image_url via PATCH
    patch_replace = client.patch(
        f"/api/products/{prod_id}",
        headers=admin,
        json={"image_url": "https://cdn.example.com/custom.webp"},
    )
    assert patch_replace.status_code == 200
    assert patch_replace.json()["image_url"] == "https://cdn.example.com/custom.webp"
    assert len(patch_replace.json()["images"]) == 1
    assert patch_replace.json()["images"][0]["url"] == "https://cdn.example.com/custom.webp"
    assert not old_file.exists()

    # Suppression de image_url via PATCH (image_url: null)
    patch_clear = client.patch(f"/api/products/{prod_id}", headers=admin, json={"image_url": None})
    assert patch_clear.status_code == 200
    assert patch_clear.json()["image_url"] is None
    assert patch_clear.json()["images"] == []

    # 4. DELETE /api/media/{folder}/{filename} en mode R2 vérifie head_object et retourne 404 si absent
    class _FakeR2Client:
        def head_object(self, Bucket, Key):
            exc = Exception("Not Found")
            exc.response = {"Error": {"Code": "404"}, "ResponseMetadata": {"HTTPStatusCode": 404}}  # type: ignore[attr-defined]
            raise exc

    monkeypatch.setattr(storage_service, "is_r2_configured", lambda: True)
    monkeypatch.setattr(settings, "R2_BUCKET_NAME", "bakery-media")
    monkeypatch.setattr(storage_service, "_get_r2_client", lambda: _FakeR2Client())
    del_missing = client.delete("/api/media/gallery/bbbbbbbbbbbbbbbbbbbbbbbb.webp", headers=admin)
    assert del_missing.status_code == 404


def test_patch_and_media_cleanup_never_delete_unrelated_product_files(client, monkeypatch, tmp_path):
    """Vérifie qu'une URL externe finissant par un nom 24-hex .webp ne supprime jamais un fichier local products/."""
    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    monkeypatch.setattr(storage_service, "is_r2_configured", lambda: False)
    admin = _login(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    cat_id = client.post("/api/categories", headers=admin, json={"name": "Securite URL", "slug": "securite-url"}).json()["id"]
    victim_name = "cccccccccccccccccccccccc.webp"
    victim_dir = tmp_path / "products"
    victim_dir.mkdir(parents=True, exist_ok=True)
    victim_file = victim_dir / victim_name
    victim_file.write_bytes(b"RIFFvictim")

    # Produit avec une URL externe ayant le même nom de fichier final que le fichier local
    prod_id = client.post(
        "/api/products",
        headers=admin,
        json={
            "category_id": cat_id,
            "name": "Produit Externe",
            "slug": "produit-externe",
            "base_price": "4000.00",
            "image_url": f"https://attacker.example/a/{victim_name}",
        },
    ).json()["id"]

    # Remplacement via PATCH ne doit PAS supprimer victim_file
    resp_patch = client.patch(f"/api/products/{prod_id}", headers=admin, json={"image_url": None})
    assert resp_patch.status_code == 200
    assert victim_file.exists()

    # Remplacement via POST /api/media/products/{id}/image depuis une URL externe ne doit PAS supprimer victim_file
    client.patch(
        f"/api/products/{prod_id}",
        headers=admin,
        json={"image_url": f"https://attacker.example/products/{victim_name}"},
    )
    resp_upload = client.post(
        f"/api/media/products/{prod_id}/image",
        headers=admin,
        files={"file": ("legit.png", _make_png(), "image/png")},
    )
    assert resp_upload.status_code == 201
    assert victim_file.exists()


def test_patch_clear_image_promotes_next_and_static_blocks_private_prefixes(client, monkeypatch, tmp_path):
    """Vérifie la promotion galerie sur PATCH image_url=null et le blocage /media/proofs/ en montage statique."""
    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    monkeypatch.setattr(storage_service, "is_r2_configured", lambda: False)
    admin = _login(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # 1. PATCH image_url=null sur un produit multi-photos promeut la photo suivante
    cat_id = client.post("/api/categories", headers=admin, json={"name": "Multi Promo", "slug": "multi-promo"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin,
        json={"category_id": cat_id, "name": "Bavarois", "slug": "bavarois", "base_price": "6000.00"},
    ).json()["id"]
    img1 = client.post(
        f"/api/media/products/{prod_id}/images",
        headers=admin,
        files={"file": ("m1.png", _make_png(), "image/png")},
    ).json()
    img2 = client.post(
        f"/api/media/products/{prod_id}/images",
        headers=admin,
        files={"file": ("m2.png", _make_png(), "image/png")},
    ).json()
    assert img1["is_primary"] is True
    assert img2["is_primary"] is False

    patched = client.patch(f"/api/products/{prod_id}", headers=admin, json={"image_url": None})
    assert patched.status_code == 200
    body = patched.json()
    assert body["image_url"] == img2["url"]
    assert len(body["images"]) == 1
    assert body["images"][0]["id"] == img2["id"]
    assert body["images"][0]["is_primary"] is True

    # 2. Le montage statique /media bloque explicitement les préfixes privés même si un fichier legacy existe
    assert client.get("/media/proofs/legacy_proof.webp").status_code == 403
    assert client.get("/media/custom_orders/legacy.webp").status_code == 403
    assert client.get("/media/whatsapp_inbox/legacy.webp").status_code == 403


def test_demote_primary_image_and_db_case_insensitive_category_index(client, monkeypatch, tmp_path):
    """Vérifie la rétrogradation d'une photo principale vers la suivante et la contrainte SQL lower(name)."""
    import pytest
    from sqlalchemy.exc import IntegrityError
    from app.core.database import get_db
    from app.models import Category

    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    monkeypatch.setattr(storage_service, "is_r2_configured", lambda: False)
    admin = _login(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # 1. Rétrograder la photo principale (is_primary=False) promeut la photo suivante
    cat_id = client.post("/api/categories", headers=admin, json={"name": "Mignardises", "slug": "mignardises"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin,
        json={"category_id": cat_id, "name": "Financier", "slug": "financier", "base_price": "1500.00"},
    ).json()["id"]
    img1 = client.post(
        f"/api/media/products/{prod_id}/images",
        headers=admin,
        files={"file": ("f1.png", _make_png(), "image/png")},
    ).json()
    img2 = client.post(
        f"/api/media/products/{prod_id}/images",
        headers=admin,
        files={"file": ("f2.png", _make_png(), "image/png")},
    ).json()
    assert img1["is_primary"] is True
    assert img2["is_primary"] is False

    demote = client.patch(
        f"/api/media/products/{prod_id}/images/{img1['id']}",
        headers=admin,
        json={"is_primary": False},
    )
    assert demote.status_code == 200
    assert demote.json()["is_primary"] is False

    prod_after = client.get(f"/api/catalog/admin/products/{prod_id}", headers=admin).json()
    assert prod_after["image_url"] == img2["url"]
    primary_ids = [im["id"] for im in prod_after["images"] if im["is_primary"]]
    assert primary_ids == [img2["id"]]

    # 2. Index unique SQL sur lower(name) empêche les doublons même en insertion directe concurrente
    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        db.add(Category(name="mignardises", slug="mignardises-dup"))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
    finally:
        db.close()


def test_audit_bugs_1_to_6_category_visibility_gallery_sync_and_orphan_cleanup(client, monkeypatch, tmp_path):
    """Vérifie les correctifs des bugs 1 à 6 (catégorie inactive, galerie création, 409 slug, anti-orphelin)."""
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from app.core.database import get_db
    from app.models import Category, Product, ProductImage

    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    monkeypatch.setattr(storage_service, "is_r2_configured", lambda: False)
    admin = _login(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Bug 1 & Bug 2 : catégorie avec produit actif bloquée en PATCH is_active=False
    cat_a = client.post("/api/categories", headers=admin, json={"name": "Cat Active", "slug": "cat-active"}).json()["id"]
    cat_b = client.post("/api/categories", headers=admin, json={"name": "Cat Inactive", "slug": "cat-inactive"}).json()["id"]
    assert client.patch(f"/api/categories/{cat_b}", headers=admin, json={"is_active": False}).status_code == 200

    # Bug 2 : création dans une catégorie inactive refusée (409)
    bad_create = client.post(
        "/api/products",
        headers=admin,
        json={"category_id": cat_b, "name": "Interdit", "slug": "interdit", "base_price": "2000.00"},
    )
    assert bad_create.status_code == 409

    # Bug 3 : création avec image_url crée immédiatement la ligne ProductImage principale
    created = client.post(
        "/api/products",
        headers=admin,
        json={
            "category_id": cat_a,
            "name": "Paris Brest",
            "slug": "paris-brest",
            "base_price": "5000.00",
            "image_url": "https://cdn.example.com/paris-brest.webp",
        },
    )
    assert created.status_code == 201
    prod_data = created.json()
    prod_id = prod_data["id"]
    assert len(prod_data["images"]) == 1
    assert prod_data["images"][0]["url"] == "https://cdn.example.com/paris-brest.webp"
    assert prod_data["images"][0]["is_primary"] is True

    # Bug 1 : PATCH is_active=False sur cat_a bloqué (409) tant qu'un produit actif y est rattaché
    assert client.patch(f"/api/categories/{cat_a}", headers=admin, json={"is_active": False}).status_code == 409

    # Bug 2 : déplacement vers catégorie inactive bloqué (409)
    assert client.patch(f"/api/products/{prod_id}", headers=admin, json={"category_id": cat_b}).status_code == 409

    # Bug 2 : défense en profondeur si une catégorie est désactivée en base directement
    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        cat_row = db.get(Category, cat_a)
        assert cat_row is not None
        cat_row.is_active = False
        db.commit()
    finally:
        db.close()

    assert client.get(f"/api/products/{prod_id}").status_code == 404
    assert client.get("/api/products/by-slug/paris-brest").status_code == 404
    assert all(item["id"] != prod_id for item in client.get("/api/products").json())

    # Réactivation de cat_a pour les tests suivants
    assert client.patch(f"/api/categories/{cat_a}", headers=admin, json={"is_active": True}).status_code == 200
    assert client.get(f"/api/products/{prod_id}").status_code == 200

    # Bug 4 : IntegrityError concurrent sur POST /api/products -> 409 (et non 500)
    orig_commit = Session.commit

    def _boom_integrity(self):
        raise IntegrityError("INSERT INTO products ...", {}, Exception("UNIQUE constraint failed"))

    monkeypatch.setattr(Session, "commit", _boom_integrity)
    resp_conflict = client.post(
        "/api/products",
        headers=admin,
        json={"category_id": cat_a, "name": "Course Slug", "slug": "course-slug", "base_price": "3000.00"},
    )
    monkeypatch.setattr(Session, "commit", orig_commit)
    assert resp_conflict.status_code == 409

    # Bug 5 : si db.commit échoue après upload sur /images, aucun fichier orphelin ne reste sur disque
    products_dir = tmp_path / "products"
    before_files = set(products_dir.iterdir()) if products_dir.exists() else set()
    monkeypatch.setattr(Session, "commit", _boom_integrity)
    resp_orphan = client.post(
        f"/api/media/products/{prod_id}/images",
        headers=admin,
        files={"file": ("fail.png", _make_png(), "image/png")},
    )
    monkeypatch.setattr(Session, "commit", orig_commit)
    assert resp_orphan.status_code == 409
    after_files = set(products_dir.iterdir()) if products_dir.exists() else set()
    assert after_files == before_files

    # Bug 6 : si product.image_url et la ligne ProductImage principale divergent, upload_product_image nettoie les 2 anciens fichiers
    f_a = "111111111111111111111111.webp"
    f_b = "222222222222222222222222.webp"
    products_dir.mkdir(parents=True, exist_ok=True)
    (products_dir / f_a).write_bytes(b"RIFFa")
    (products_dir / f_b).write_bytes(b"RIFFb")

    db_gen2 = client.app.dependency_overrides[get_db]()
    db2 = next(db_gen2)
    try:
        p_row = db2.get(Product, prod_id)
        assert p_row is not None
        p_row.image_url = f"/media/products/{f_a}"
        for im in p_row.images:
            im.url = f"/media/products/{f_b}"
            im.is_primary = True
        db2.commit()
    finally:
        db2.close()

    resp_replace = client.post(
        f"/api/media/products/{prod_id}/image",
        headers=admin,
        files={"file": ("new.png", _make_png(), "image/png")},
    )
    assert resp_replace.status_code == 201
    assert not (products_dir / f_a).exists()
    assert not (products_dir / f_b).exists()


def test_search_like_wildcards_escaped_and_option_out_decoupled(client):
    """Vérifie l'échappement des jokers LIKE (%, _) dans q et le découplage de ProductOptionOut."""
    from decimal import Decimal
    from app.modules.catalog.schemas import ProductOptionOut

    admin = _login(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    cat_id = client.post("/api/categories", headers=admin, json={"name": "Chocolats", "slug": "chocolats"}).json()["id"]
    client.post(
        "/api/products",
        headers=admin,
        json={"category_id": cat_id, "name": "Tablette 70% Cacao", "slug": "tablette-70", "base_price": "2500.00"},
    )
    client.post(
        "/api/products",
        headers=admin,
        json={"category_id": cat_id, "name": "Rocher_Noisette", "slug": "rocher-noisette", "base_price": "2000.00"},
    )
    client.post(
        "/api/products",
        headers=admin,
        json={"category_id": cat_id, "name": "Brioche Nature", "slug": "brioche-nature", "base_price": "1500.00"},
    )

    res_percent = client.get("/api/products", params={"q": "%"}).json()
    assert [p["slug"] for p in res_percent] == ["tablette-70"]

    res_underscore = client.get("/api/products", params={"q": "_"}).json()
    assert [p["slug"] for p in res_underscore] == ["rocher-noisette"]

    res_admin_percent = client.get("/api/catalog/admin/products", headers=admin, params={"q": "%"}).json()
    assert [p["slug"] for p in res_admin_percent] == ["tablette-70"]

    # ProductOptionOut tolère d'éventuelles données historiques qui ne passeraient plus les validateurs d'entrée
    legacy_opt = ProductOptionOut.model_validate(
        {"id": 1, "option_type": "x", "name": " ", "price_delta": Decimal("0.00"), "is_active": True}
    )
    assert legacy_opt.id == 1
    assert legacy_opt.option_type == "x"









