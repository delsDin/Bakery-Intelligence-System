"""Tests automatisés du module d'upload et de compression d'images WebP.

Ce fichier vérifie la validation MIME, le rejet des fichiers corrompus ou trop
volumineux, le redimensionnement automatique, la conversion WebP, la mise à jour
de l'image d'un produit, la consultation de la galerie et la suppression sécurisée.
"""

from io import BytesIO

from PIL import Image

from app.core.config import settings


def _login_admin(client) -> dict[str, str]:
    """Authentifie l'administrateur initial et retourne les en-têtes Bearer."""
    resp = client.post(
        "/api/auth/staff/login",
        json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": settings.DEFAULT_ADMIN_PASSWORD},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _make_png_bytes(width: int = 2000, height: int = 1000) -> bytes:
    """Génère une image PNG en mémoire aux dimensions demandées."""
    buf = BytesIO()
    img = Image.new("RGB", (width, height), color=(210, 120, 80))
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_upload_resize_webp_gallery_and_delete(client, tmp_path, monkeypatch):
    """Vérifie le cycle complet d'upload, redimensionnement WebP, galerie et suppression."""
    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    admin_headers = _login_admin(client)

    # Envoi d'une image 2000x1000 qui doit être redimensionnée à max 1600x800 en WebP
    png_bytes = _make_png_bytes(2000, 1000)
    resp = client.post(
        "/api/media/upload?folder=gallery",
        headers=admin_headers,
        files={"file": ("gateau.png", png_bytes, "image/png")},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["content_type"] == "image/webp"
    assert data["filename"].endswith(".webp")
    assert data["width"] == 1600
    assert data["height"] == 800
    assert data["url"].startswith("/media/gallery/")

    # Consultation publique de la galerie
    gallery = client.get("/api/media/gallery")
    assert gallery.status_code == 200
    assert len(gallery.json()) == 1
    assert gallery.json()[0]["filename"] == data["filename"]

    # Suppression par l'administrateur
    delete_resp = client.delete(f"/api/media/gallery/{data['filename']}", headers=admin_headers)
    assert delete_resp.status_code == 204
    assert client.get("/api/media/gallery").json() == []


def test_upload_product_image_updates_product_url(client, tmp_path, monkeypatch):
    """Vérifie que l'upload sur un produit met à jour automatiquement product.image_url."""
    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    admin_headers = _login_admin(client)

    cat_id = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": "Tartes", "slug": "tartes"},
    ).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Citron", "slug": "tarte-citron", "base_price": "8000.00"},
    ).json()["id"]

    upload_resp = client.post(
        f"/api/media/products/{prod_id}/image",
        headers=admin_headers,
        files={"file": ("citron.png", _make_png_bytes(800, 600), "image/png")},
    )
    assert upload_resp.status_code == 201
    uploaded_url = upload_resp.json()["url"]

    product = client.get(f"/api/products/{prod_id}").json()
    assert product["image_url"] == uploaded_url


def test_upload_validation_rejects_invalid_mime_corrupt_and_oversized(client, tmp_path, monkeypatch):
    """Vérifie le rejet des types MIME non autorisés, fichiers corrompus et tailles excessives."""
    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    admin_headers = _login_admin(client)

    # Type MIME refusé
    bad_mime = client.post(
        "/api/media/upload?folder=products",
        headers=admin_headers,
        files={"file": ("script.txt", b"hello", "text/plain")},
    )
    assert bad_mime.status_code == 400

    # Contenu corrompu malgré un MIME image/png
    corrupt = client.post(
        "/api/media/upload?folder=products",
        headers=admin_headers,
        files={"file": ("fake.png", b"not-a-real-image", "image/png")},
    )
    assert corrupt.status_code == 400

    # Dossier cible non autorisé
    bad_folder = client.post(
        "/api/media/upload?folder=../../etc",
        headers=admin_headers,
        files={"file": ("ok.png", _make_png_bytes(100, 100), "image/png")},
    )
    assert bad_folder.status_code == 400

    # Taille dépassée (limite abaissée à 1 Mo pour le test)
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE_MB", 1)
    oversized = client.post(
        "/api/media/upload?folder=products",
        headers=admin_headers,
        files={"file": ("huge.png", b"\x00" * (1024 * 1024 + 10), "image/png")},
    )
    assert oversized.status_code == 413

