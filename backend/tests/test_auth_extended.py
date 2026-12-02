"""Tests automatisés des fonctionnalités avancées d'authentification (tâche 1.3).

Ce fichier couvre le renouvellement de session par refresh token, l'isolation des
types de jetons JWT, le changement de mot de passe et la réinitialisation par
jeton temporaire signé pour le personnel et les clients.
"""

from app.core.config import settings


def test_refresh_token_and_type_isolation(client):
    """Vérifie le renouvellement par refresh token et le refus d'un refresh token en accès direct."""
    login = client.post(
        "/api/auth/staff/login",
        json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": settings.DEFAULT_ADMIN_PASSWORD},
    )
    assert login.status_code == 200
    tokens = login.json()
    assert tokens["refresh_token"] is not None

    # Un refresh token ne doit jamais être accepté sur un endpoint protégé par access token
    rejected = client.get(
        "/api/auth/staff/me",
        headers={"Authorization": f"Bearer {tokens['refresh_token']}"},
    )
    assert rejected.status_code == 401

    # Renouvellement valide de la session
    refreshed = client.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 200
    new_access = refreshed.json()["access_token"]
    assert client.get("/api/auth/staff/me", headers={"Authorization": f"Bearer {new_access}"}).status_code == 200

    # Un access token ne doit pas être accepté sur /refresh
    bad_refresh = client.post("/api/auth/refresh", json={"refresh_token": tokens["access_token"]})
    assert bad_refresh.status_code == 401


def test_staff_and_customer_change_password(client):
    """Vérifie le changement de mot de passe côté personnel et côté client."""
    # Personnel
    login = client.post(
        "/api/auth/staff/login",
        json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": settings.DEFAULT_ADMIN_PASSWORD},
    )
    staff_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    wrong = client.post(
        "/api/auth/staff/change-password",
        headers=staff_headers,
        json={"current_password": "WrongPassword!", "new_password": "NewAdminPassword1!"},
    )
    assert wrong.status_code == 400

    ok = client.post(
        "/api/auth/staff/change-password",
        headers=staff_headers,
        json={"current_password": settings.DEFAULT_ADMIN_PASSWORD, "new_password": "NewAdminPassword1!"},
    )
    assert ok.status_code == 200

    assert (
        client.post(
            "/api/auth/staff/login",
            json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": "NewAdminPassword1!"},
        ).status_code
        == 200
    )

    # Client
    reg = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Saliou", "last_name": "Bello", "phone": "+22997000123", "password": "OldPassword1!"},
    )
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    assert (
        client.post(
            "/api/auth/customer/change-password",
            headers=cust_headers,
            json={"current_password": "OldPassword1!", "new_password": "NewClientPass1!"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/auth/customer/login",
            json={"phone": "+22997000123", "password": "NewClientPass1!"},
        ).status_code
        == 200
    )


def test_password_reset_flow(client):
    """Vérifie la demande et la confirmation de réinitialisation de mot de passe client."""
    client.post(
        "/api/auth/customer/register",
        json={"first_name": "Nadia", "last_name": "Kone", "phone": "+22997000456", "password": "InitialPass1!"},
    )

    req = client.post(
        "/api/auth/password-reset/request",
        json={"account_type": "customer", "identifier": "+22997000456"},
    )
    assert req.status_code == 200
    reset_token = req.json()["debug_reset_token"]
    assert reset_token is not None

    # Le jeton de reset ne doit pas ouvrir l'accès au profil client
    assert (
        client.get("/api/auth/customer/me", headers={"Authorization": f"Bearer {reset_token}"}).status_code == 401
    )

    confirm = client.post(
        "/api/auth/password-reset/confirm",
        json={"reset_token": reset_token, "new_password": "ResetSuccess1!"},
    )
    assert confirm.status_code == 200

    assert (
        client.post(
            "/api/auth/customer/login",
            json={"phone": "+22997000456", "password": "ResetSuccess1!"},
        ).status_code
        == 200
    )

