"""Tests de sécurité P0 du module customers et du rattachement OTP.

Vérifie :
1. Aucune persistance en clair des jetons de réinitialisation ni des codes PIN / OTP dans notifications.message.
2. Un commercial ne peut pas lire les notifications internes staff (customer_id=None) ni escalader vers admin.
3. Le rattachement d'une fiche client existante sans mot de passe exige un OTP valide via /api/auth/customer/claim/request.
4. CustomerSelfOut masque le champ interne `notes` sur GET /api/auth/customer/me et PATCH /api/customers/me.
"""

from app.core.config import settings
from app.modules.customers import notification_service


def _staff_headers(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_p0_reset_token_never_persisted_and_commercial_cannot_hijack_admin(client, monkeypatch):
    """Un commercial ne peut lire ni les notifications staff ni aucun jeton de reset en clair."""
    admin_headers = _staff_headers(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # Création d'un compte commercial (dispose de customers:notifications:send)
    assert (
        client.post(
            "/api/users",
            headers=admin_headers,
            json={
                "full_name": "Commercial Test",
                "email": "commercial.p0@bakery.com",
                "password": "Password123!",
                "role_codes": ["commercial"],
            },
        ).status_code
        == 201
    )
    comm_headers = _staff_headers(client, "commercial.p0@bakery.com", "Password123!")

    # Capture de l'e-mail réellement envoyé au fournisseur (doit contenir le jeton via sensitive_body)
    sent_bodies: list[str] = []
    monkeypatch.setattr(settings, "EMAIL_ENABLED", True)
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "http_api")
    monkeypatch.setattr(settings, "EMAIL_API_URL", "https://mail.test/send")
    monkeypatch.setattr(settings, "EMAIL_API_KEY", "test-mail-key")
    monkeypatch.setattr(
        notification_service,
        "dispatch_email_http",
        lambda to_email, subject, body: (sent_bodies.append(body) or True, "mail_reset_1", None),
    )

    reset_resp = client.post(
        "/api/auth/password-reset/request",
        json={"account_type": "staff", "identifier": settings.DEFAULT_ADMIN_EMAIL},
    )
    assert reset_resp.status_code == 200
    real_token = reset_resp.json()["debug_reset_token"]
    assert real_token is not None

    # Le fournisseur externe reçoit bien le vrai jeton
    assert any(real_token in body for body in sent_bodies)

    # Le commercial ne voit aucune notification staff (customer_id=None) ni le jeton
    comm_notifs = client.get("/api/notifications", headers=comm_headers)
    assert comm_notifs.status_code == 200
    assert all(n["customer_id"] is not None for n in comm_notifs.json())
    assert all(real_token not in n["message"] for n in comm_notifs.json())

    # Même un admin ne lit jamais le jeton en clair dans notifications.message
    admin_notifs = client.get("/api/notifications", headers=admin_headers)
    assert admin_notifs.status_code == 200
    assert all(real_token not in n["message"] for n in admin_notifs.json())


def test_p0_delivery_pin_sent_to_provider_but_masked_in_db(client, monkeypatch):
    """Le PIN de livraison est transmis au fournisseur externe mais jamais persisté en clair en base."""
    admin_headers = _staff_headers(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "P0 Cat", "slug": "p0-cat"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte P0", "slug": "tarte-p0", "base_price": "5000", "min_prep_hours": 0},
    ).json()["id"]

    reg = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Koffi",
            "last_name": "Pin",
            "phone": "+22997007711",
            "email": "koffi.pin@example.com",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201
    cust_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    sms_sent: list[str] = []
    monkeypatch.setattr(settings, "SMS_ENABLED", True)
    monkeypatch.setattr(settings, "SMS_API_URL", "https://sms.test/send")
    monkeypatch.setattr(settings, "SMS_API_KEY", "test-sms-key")
    monkeypatch.setattr(
        notification_service,
        "dispatch_sms_http",
        lambda to_phone, body: (sms_sent.append(body) or True, "sms_pin_1", None),
    )

    order = client.post(
        "/api/orders/customer",
        headers=cust_headers,
        json={
            "reception_mode": "livraison",
            "delivery": {
                "recipient_name": "Koffi Pin",
                "recipient_phone": "+22997007711",
                "address": "Cotonou Fidjrossè",
            },
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    ).json()
    pin = order["delivery"]["delivery_pin"]
    assert pin is not None

    # Le SMS externe a bien reçu le PIN réel
    assert any(pin in msg for msg in sms_sent)

    # Aucune notification persistée en base (admin ou client) ne contient le PIN en clair
    all_notifs = client.get("/api/notifications", headers=admin_headers).json()
    assert len(all_notifs) >= 1
    assert all(pin not in n["message"] for n in all_notifs)

    my_notifs = client.get("/api/notifications/customer/mine", headers=cust_headers).json()
    assert len(my_notifs) >= 1
    assert all(pin not in n["message"] for n in my_notifs)


def test_p0_customer_claim_requires_otp_and_self_out_hides_notes(client, monkeypatch):
    """Bloque la prise de contrôle d'une fiche sans mot de passe, valide l'OTP et masque `notes` côté client."""
    admin_headers = _staff_headers(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    # 1. Fiche créée par le staff sans mot de passe et avec une note interne sensible
    created = client.post(
        "/api/customers",
        headers=admin_headers,
        json={
            "first_name": "Amina",
            "last_name": "Boutique",
            "phone": "+22997008822",
            "notes": "Client difficile, surveiller acompte",
        },
    )
    assert created.status_code == 201
    cust_id = created.json()["id"]

    # 2. Tentative d'inscription directe sur ce numéro sans OTP -> 403 Forbidden
    takeover = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Attaquant",
            "last_name": "Test",
            "phone": "+22997008822",
            "password": "Password123!",
        },
    )
    assert takeover.status_code == 403

    # 3. Demande de code OTP -> le SMS externe reçoit le code, pas la base notifications.message
    otp_sms: list[str] = []
    monkeypatch.setattr(settings, "SMS_ENABLED", True)
    monkeypatch.setattr(settings, "SMS_API_URL", "https://sms.test/send")
    monkeypatch.setattr(settings, "SMS_API_KEY", "test-sms-key")
    monkeypatch.setattr(
        notification_service,
        "dispatch_sms_http",
        lambda to_phone, body: (otp_sms.append(body) or True, "sms_otp_1", None),
    )

    claim_req = client.post("/api/auth/customer/claim/request", json={"phone": "+22997008822"})
    assert claim_req.status_code == 200
    claim_body = claim_req.json()
    claim_token = claim_body["claim_token"]
    otp_code = claim_body["debug_otp"]
    assert claim_token is not None
    assert otp_code is not None and len(otp_code) == 6
    assert any(otp_code in msg for msg in otp_sms)

    # L'OTP n'est jamais stocké en clair dans notifications.message
    notifs = client.get(f"/api/notifications?customer_id={cust_id}", headers=admin_headers).json()
    assert all(otp_code not in n["message"] for n in notifs)

    # 4. Mauvais code OTP -> 400 Bad Request
    wrong_otp = "000000" if otp_code != "000000" else "111111"
    bad_claim = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Amina",
            "last_name": "Boutique",
            "phone": "+22997008822",
            "password": "Password123!",
            "claim_token": claim_token,
            "claim_otp": wrong_otp,
        },
    )
    assert bad_claim.status_code == 400

    # 5. Bon code OTP -> 201 Created, même fiche rattachée et phone_verified_at renseigné
    ok_claim = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Amina",
            "last_name": "Boutique",
            "phone": "+22997008822",
            "email": "amina.boutique@example.com",
            "password": "Password123!",
            "claim_token": claim_token,
            "claim_otp": otp_code,
        },
    )
    assert ok_claim.status_code == 201
    cust_headers = {"Authorization": f"Bearer {ok_claim.json()['access_token']}"}

    # 6. GET /api/auth/customer/me et PATCH /api/customers/me ne doivent jamais exposer `notes`
    me = client.get("/api/auth/customer/me", headers=cust_headers)
    assert me.status_code == 200
    me_body = me.json()
    assert me_body["id"] == cust_id
    assert me_body["phone_verified_at"] is not None
    assert "notes" not in me_body

    patched_me = client.patch(
        "/api/customers/me",
        headers=cust_headers,
        json={"first_name": "Amina Modifiée"},
    )
    assert patched_me.status_code == 200
    assert "notes" not in patched_me.json()

    # Le staff voit toujours les notes internes sur GET /api/customers/{id}
    staff_view = client.get(f"/api/customers/{cust_id}", headers=admin_headers)
    assert staff_view.status_code == 200
    assert staff_view.json()["notes"] == "Client difficile, surveiller acompte"

