"""Tests automatisés du service de parrainage et du portefeuille client non retirable.

Couvre les trois modes de récompense configurables (crédit portefeuille interne,
code de réduction individuel à usage unique et cadeau fidélité), le débit
atomique du portefeuille sur une future commande, le calcul du solde après
paiement, les règles anti-fraude et le contrôle d'accès RBAC.
"""

from app.core.config import settings


def _login_admin(client) -> dict[str, str]:
    """Authentifie l'administrateur et retourne les en-têtes Bearer."""
    resp = client.post(
        "/api/auth/staff/login",
        json={"email": settings.DEFAULT_ADMIN_EMAIL, "password": settings.DEFAULT_ADMIN_PASSWORD},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _complete_order(client, admin_headers: dict[str, str], order_id: int) -> None:
    """Règle intégralement la commande puis la fait avancer jusqu'au statut terminée."""
    order = client.get(f"/api/orders/{order_id}", headers=admin_headers).json()
    if float(order["balance_due"]) > 0:
        pay = client.post(
            "/api/payments",
            headers=admin_headers,
            json={"order_id": order_id, "amount": order["balance_due"], "method": "especes"},
        )
        assert pay.status_code == 201
    for st in ("confirmee", "en_preparation", "prete", "livree_ou_retiree", "terminee"):
        resp = client.patch(f"/api/orders/{order_id}/status", headers=admin_headers, json={"status": st})
        assert resp.status_code == 200


def test_referral_wallet_credit_and_order_deduction(client):
    """Vérifie le parrainage en mode crédit portefeuille et son utilisation sans retrait."""
    admin_headers = _login_admin(client)

    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Cakes", "slug": "cakes-ref"}).json()["id"]
    small_prod = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Mini Cupcake", "slug": "mini-cupcake", "base_price": "2000.00"},
    ).json()["id"]
    big_prod = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Gateau Royal", "slug": "gateau-royal-ref", "base_price": "10000.00"},
    ).json()["id"]

    # Configuration parrainage : crédit portefeuille de 2500 FCFA dès 5000 FCFA de commande
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={
            "referral_enabled": True,
            "referral_reward_type": "wallet_credit",
            "referral_reward_value": "2500.00",
            "referral_min_order_amount": "5000.00",
        },
    )

    # Inscription du parrain et récupération de son code unique
    parrain_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Parrain", "last_name": "One", "phone": "+22997010101", "password": "Password123!"},
    ).json()["access_token"]
    parrain_headers = {"Authorization": f"Bearer {parrain_token}"}

    ref_info = client.get("/api/referrals/me", headers=parrain_headers).json()
    ref_code = ref_info["referral_code"]
    assert ref_code.startswith("PAR-")
    assert ref_info["wallet_balance"] == "0.00"
    assert ref_info["wallet_withdrawable"] is False

    # Inscription du filleul avec le code du parrain
    filleul_token = client.post(
        "/api/auth/customer/register",
        json={
            "first_name": "Filleul",
            "last_name": "One",
            "phone": "+22997010102",
            "password": "Password123!",
            "referral_code": ref_code,
        },
    ).json()["access_token"]
    filleul_headers = {"Authorization": f"Bearer {filleul_token}"}

    # 1re commande sous le seuil (2000 < 5000) : ne déclenche pas la récompense
    small_order_id = client.post(
        "/api/orders/customer",
        headers=filleul_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": small_prod, "quantity": 1}]},
    ).json()["id"]
    _complete_order(client, admin_headers, small_order_id)
    assert client.get("/api/referrals/wallet/me", headers=parrain_headers).json()["wallet_balance"] == "0.00"

    # Commande éligible (10000 >= 5000) terminée : crédit de 2500 FCFA versé au parrain
    big_order_id = client.post(
        "/api/orders/customer",
        headers=filleul_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": big_prod, "quantity": 1}]},
    ).json()["id"]
    _complete_order(client, admin_headers, big_order_id)

    wallet = client.get("/api/referrals/wallet/me", headers=parrain_headers).json()
    assert wallet["wallet_balance"] == "2500.00"
    assert wallet["wallet_withdrawable"] is False
    assert len(wallet["transactions"]) == 1
    assert wallet["transactions"][0]["transaction_type"] == "credit_parrainage"

    # Le parrain utilise son crédit interne sur une nouvelle commande de 10000 FCFA => reste 7500 FCFA à payer
    parrain_order = client.post(
        "/api/orders/customer",
        headers=parrain_headers,
        json={
            "reception_mode": "retrait",
            "use_wallet_credit": True,
            "items": [{"product_id": big_prod, "quantity": 1}],
        },
    ).json()
    assert parrain_order["total_amount"] == "10000.00"
    assert parrain_order["wallet_credit_used"] == "2500.00"
    assert parrain_order["balance_due"] == "7500.00"

    # Le portefeuille du parrain est revenu à 0 avec une écriture debit_commande
    wallet_after = client.get("/api/referrals/wallet/me", headers=parrain_headers).json()
    assert wallet_after["wallet_balance"] == "0.00"
    assert wallet_after["transactions"][0]["transaction_type"] == "debit_commande"

    # Paiement du solde exact (7500) accepté, surpaiement refusé
    assert (
        client.post(
            "/api/payments",
            headers=admin_headers,
            json={"order_id": parrain_order["id"], "amount": "8000.00", "method": "especes"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/payments",
            headers=admin_headers,
            json={"order_id": parrain_order["id"], "amount": "7500.00", "method": "especes"},
        ).status_code
        == 201
    )
    assert client.get(f"/api/orders/{parrain_order['id']}", headers=admin_headers).json()["balance_due"] == "0.00"


def test_referral_discount_gift_and_antifraud(client):
    """Vérifie les modes réduction individuelle, cadeau fidélité et les règles anti-fraude."""
    admin_headers = _login_admin(client)

    cat_id = client.post("/api/categories", headers=admin_headers, json={"name": "Tartes", "slug": "tartes-ref"}).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Fraise", "slug": "tarte-fraise", "base_price": "8000.00"},
    ).json()["id"]

    # Code inconnu rejeté (404)
    assert (
        client.post(
            "/api/auth/customer/register",
            json={
                "first_name": "Bad",
                "last_name": "Ref",
                "phone": "+22997020200",
                "password": "Password123!",
                "referral_code": "PAR-INCONNU",
            },
        ).status_code
        == 404
    )

    # Parrain
    p_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "Parrain", "last_name": "Two", "phone": "+22997020201", "password": "Password123!"},
    ).json()["access_token"]
    p_headers = {"Authorization": f"Bearer {p_token}"}
    ref_code = client.get("/api/referrals/me", headers=p_headers).json()["referral_code"]

    # Mode DISCOUNT : génère un code promo individuel de 1500 FCFA utilisable 1 seule fois
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={"referral_reward_type": "discount", "referral_reward_value": "1500.00", "referral_min_order_amount": "5000.00"},
    )
    f1_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "F1", "last_name": "Test", "phone": "+22997020202", "password": "Password123!", "referral_code": ref_code},
    ).json()["access_token"]
    f1_headers = {"Authorization": f"Bearer {f1_token}"}
    o1 = client.post(
        "/api/orders/customer",
        headers=f1_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()["id"]
    _complete_order(client, admin_headers, o1)

    my_refs = client.get("/api/referrals/me", headers=p_headers).json()["referrals"]
    promo_code = my_refs[0]["promo_code_generated"]
    assert promo_code is not None and promo_code.startswith("PARRAIN-")

    # 1re utilisation du code promo acceptée, 2e rejetée (max_uses=1)
    discounted = client.post(
        "/api/orders/customer",
        headers=p_headers,
        json={"reception_mode": "retrait", "promotion_code": promo_code, "items": [{"product_id": prod_id, "quantity": 1}]},
    )
    assert discounted.status_code == 201
    assert discounted.json()["discount_amount"] == "1500.00"
    assert (
        client.post(
            "/api/orders/customer",
            headers=p_headers,
            json={"reception_mode": "retrait", "promotion_code": promo_code, "items": [{"product_id": prod_id, "quantity": 1}]},
        ).status_code
        == 400
    )

    # Mode GIFT : attribue un cadeau dans loyalty_rewards
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={"referral_reward_type": "gift", "referral_reward_label": "Boite de 4 macarons offerte"},
    )
    f2_token = client.post(
        "/api/auth/customer/register",
        json={"first_name": "F2", "last_name": "Test", "phone": "+22997020203", "password": "Password123!", "referral_code": ref_code},
    ).json()["access_token"]
    f2_headers = {"Authorization": f"Bearer {f2_token}"}
    o2 = client.post(
        "/api/orders/customer",
        headers=f2_headers,
        json={"reception_mode": "retrait", "items": [{"product_id": prod_id, "quantity": 1}]},
    ).json()["id"]
    _complete_order(client, admin_headers, o2)

    loyalty = client.get("/api/engagement/loyalty/me", headers=p_headers).json()
    assert any(r["description"] == "Boite de 4 macarons offerte" for r in loyalty["rewards"])

    # Programme désactivé : inscription avec code refusée (400)
    client.patch("/api/settings", headers=admin_headers, json={"referral_enabled": False})
    assert (
        client.post(
            "/api/auth/customer/register",
            json={"first_name": "F3", "last_name": "Test", "phone": "+22997020204", "password": "Password123!", "referral_code": ref_code},
        ).status_code
        == 400
    )

    # RBAC : liste globale accessible à admin, refusée à un client (403)
    assert len(client.get("/api/referrals", headers=admin_headers).json()) == 2
    assert client.get("/api/referrals", headers=p_headers).status_code == 403

