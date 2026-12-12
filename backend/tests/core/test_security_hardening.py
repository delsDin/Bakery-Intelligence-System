"""Tests automatisés du durcissement sécurité et des contrôles métier.

Couvre l'invalidation immédiate des jetons JWT via token_version, la révocation
globale de sessions, l'usage unique des jetons de réinitialisation, le rate
limiting avec X-Forwarded-For, la normalisation des numéros de téléphone, le
délai minimum de préparation, le contrôle des moyens de paiement actifs, le
nettoyage des anciennes images produits et les endpoints POST de rafraîchissement.
"""

from datetime import datetime, timedelta, timezone
from io import BytesIO

from PIL import Image

from app.core.config import settings


def _login_admin(client) -> dict[str, str]:
    """Authentifie l'administrateur et retourne les en-têtes Bearer."""
    resp = client.post(
        "/api/auth/staff/login",
        json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": settings.DEFAULT_ADMIN_PASSWORD},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _make_png() -> bytes:
    """Génère une petite image PNG valide en mémoire."""
    buf = BytesIO()
    Image.new("RGB", (100, 100), color=(100, 150, 200)).save(buf, format="PNG")
    return buf.getvalue()


def test_token_revocation_on_password_change_logout_and_single_use_reset(client):
    """Vérifie l'invalidation des JWT après changement de mot de passe, logout et reset unique."""
    # Connexion client et récupération des jetons initiaux
    reg = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Aicha", "last_name": "Toure", "phone": "+229 97 55-44.33", "password": "Password123!"},
    )
    assert reg.status_code == 201
    old_access = reg.json()["access_token"]
    old_refresh = reg.json()["refresh_token"]

    # Normalisation téléphone : connexion avec format compact et doublon refusé
    assert (
        client.post(
            "/api/auth/customer/login",
            json={"phone": "+22997554433", "password": "Password123!"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/auth/customer/register",
            json={"first_name": "Dup", "last_name": "Dup", "phone": "+229 (97) 55 44 33", "password": "Password123!"},
        ).status_code
        == 409
    )

    # Changement de mot de passe : les anciens access et refresh tokens deviennent invalides
    assert (
        client.post(
            "/api/auth/customer/change-password",
            headers={"Authorization": f"Bearer {old_access}"},
            json={"current_password": "Password123!", "new_password": "NewPassword456!"},
        ).status_code
        == 200
    )
    assert client.get("/api/auth/customer/me", headers={"Authorization": f"Bearer {old_access}"}).status_code == 401
    assert client.post("/api/auth/refresh", json={"refresh_token": old_refresh}).status_code == 401

    # Réinitialisation de mot de passe : le jeton ne peut être consommé qu'une seule fois
    reset_req = client.post(
        "/api/auth/password-reset/request",
        json={"account_type": "customer", "identifier": "+229 97 55 44 33"},
    )
    reset_token = reset_req.json()["debug_reset_token"]
    assert reset_token is not None

    assert (
        client.post(
            "/api/auth/password-reset/confirm",
            json={"reset_token": reset_token, "new_password": "FinalPassword789!"},
        ).status_code
        == 200
    )
    # Seconde tentative avec le même jeton refusée (400)
    assert (
        client.post(
            "/api/auth/password-reset/confirm",
            json={"reset_token": reset_token, "new_password": "AnotherPass999!"},
        ).status_code
        == 400
    )

    # Révocation globale des sessions (logout-all) côté staff
    admin_headers = _login_admin(client)
    assert client.post("/api/auth/staff/logout-all", headers=admin_headers).status_code == 200
    assert client.get("/api/auth/staff/me", headers=admin_headers).status_code == 401


def test_rate_limit_with_forwarded_ip_isolation(client):
    """Vérifie le rate limiting sur password-reset et l'isolation par IP X-Forwarded-For."""
    for _ in range(settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS):
        resp = client.post(
            "/api/auth/password-reset/request",
            headers={"X-Forwarded-For": "203.0.113.10"},
            json={"account_type": "staff", "identifier": "unknown@bakery.com"},
        )
        assert resp.status_code == 200

    # L'IP 203.0.113.10 est bloquée (429)
    blocked = client.post(
        "/api/auth/password-reset/request",
        headers={"X-Forwarded-For": "203.0.113.10"},
        json={"account_type": "staff", "identifier": "unknown@bakery.com"},
    )
    assert blocked.status_code == 429

    # Une autre IP reste autorisée (200)
    other_ip = client.post(
        "/api/auth/password-reset/request",
        headers={"X-Forwarded-For": "203.0.113.20"},
        json={"account_type": "staff", "identifier": "unknown@bakery.com"},
    )
    assert other_ip.status_code == 200


def test_prep_lead_time_payment_methods_image_cleanup_and_refresh(client, tmp_path, monkeypatch):
    """Vérifie délai de préparation, moyens de paiement actifs, suppression d'ancienne image et refresh ML."""
    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))
    admin_headers = _login_admin(client)

    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Pièces montées", "slug": "pieces"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Wedding Cake", "slug": "wedding-cake", "base_price": "50000.00", "min_prep_hours": 48},
    ).json()["id"]

    # Audit log créé lors de la création et de la modification du prix produit
    client.patch(f"/api/products/{prod_id}", headers=admin_headers, json={"base_price": "55000.00"})
    audit_actions = [log["action"] for log in client.get("/api/audit-logs?entity_type=product", headers=admin_headers).json()]
    assert "create_product" in audit_actions
    assert "update_product" in audit_actions

    # Remplacement d'image produit : l'ancien fichier WebP doit être supprimé du disque
    img1 = client.post(
        f"/api/media/products/{prod_id}/image",
        headers=admin_headers,
        files={"file": ("v1.png", _make_png(), "image/png")},
    ).json()
    img2 = client.post(
        f"/api/media/products/{prod_id}/image",
        headers=admin_headers,
        files={"file": ("v2.png", _make_png(), "image/png")},
    ).json()
    assert not (tmp_path / "products" / img1["filename"]).exists()
    assert (tmp_path / "products" / img2["filename"]).exists()

    # Délai minimum de préparation : 2 heures refusé (400), 50 heures accepté (201)
    cust_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Clarisse", "last_name": "Hounkpe", "phone": "+22997666777", "password": "Password123!"},
    ).json()["access_token"]
    cust_headers = {"Authorization": f"Bearer {cust_token}"}

    too_soon = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    assert (
        client.post(
            "/api/orders/customer",
            headers=cust_headers,
            json={"reception_mode": "retrait", "requested_datetime": too_soon, "items": [{"product_id": prod_id, "quantity": 1}]},
        ).status_code
        == 400
    )

    valid_date = (datetime.now(timezone.utc) + timedelta(hours=50)).isoformat()
    order_id = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={"reception_mode": "retrait", "requested_datetime": valid_date, "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()["id"]

    # Désactivation des espèces dans shop_settings : paiement espèces refusé (400), Mobile Money accepté (201)
    client.patch("/api/settings", headers=admin_headers, json={"accept_cash": False, "accept_mobile_money": True})
    assert (
        client.post(
            "/api/payments",
            headers=admin_headers,
            json={"order_id": order_id, "amount": "10000.00", "method": "especes"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/payments",
            headers=admin_headers,
            json={"order_id": order_id, "amount": "10000.00", "method": "mobile_money"},
        ).status_code
        == 201
    )

    # Endpoints POST de rafraîchissement analytique réservés à l'administrateur
    assert client.post("/api/analytics/segments/refresh", headers=admin_headers).status_code == 200
    assert client.post("/api/analytics/forecasts/sales/refresh?horizon_days=7", headers=admin_headers).status_code == 200
    assert client.post("/api/analytics/segments/refresh", headers=cust_headers).status_code == 403

