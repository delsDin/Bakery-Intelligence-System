"""Tests du planning de fabrication atelier (capacités, fournées, étapes et charge).

Couvre la capacité journalière, la création et le contrôle de dépassement,
la validation RBAC et opérateur, le suivi étape par étape avec auto-démarrage,
la clôture avec pertes, la génération idempotente depuis commandes et la
synthèse journalière par opérateur.
"""

from datetime import date, timedelta

from app.core.config import settings


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _admin_headers(client) -> dict[str, str]:
    return _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)


def _create_staff_user(client, admin_headers: dict[str, str], email: str, full_name: str, roles: list[str]) -> tuple[int, dict[str, str]]:
    password = "StaffPassword123!"
    resp = client.post(
        "/api/users",
        headers=admin_headers,
        json={"email": email, "full_name": full_name, "password": password, "role_codes": roles},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"], _login_staff(client, email, password)


def _seed_product(client, admin_headers: dict[str, str], suffix: str) -> int:
    cat_resp = client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": f"Cat Plan {suffix}", "slug": f"cat-plan-{suffix}"},
    )
    assert cat_resp.status_code == 201
    prod_resp = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat_resp.json()["id"],
            "name": f"Brioche {suffix}",
            "slug": f"brioche-{suffix}",
            "base_price": "2500.00",
            "packaging_cost": "200.00",
            "is_active": True,
        },
    )
    assert prod_resp.status_code == 201
    return prod_resp.json()["id"]


def test_production_capacity_batch_creation_and_operator_validation(client):
    """Vérifie la capacité journalière, la validation d'opérateur et l'isolation RBAC."""
    admin_headers = _admin_headers(client)
    prod_user_id, prod_headers = _create_staff_user(
        client, admin_headers, "patissier@bakery-atelier.com", "Chef Pâtissier", ["production"]
    )
    comm_user_id, comm_headers = _create_staff_user(
        client, admin_headers, "vendeur@bakery-atelier.com", "Agent Commercial", ["commercial"]
    )
    product_id = _seed_product(client, admin_headers, "cap")
    target_date = "2026-12-10"

    # Commercial peut consulter mais pas modifier la capacité ni créer une fournée
    assert client.get("/api/production/capacities", headers=comm_headers).status_code == 200
    assert (
        client.put(
            f"/api/production/capacities/{target_date}",
            headers=comm_headers,
            json={"max_units": 30, "max_batches": 5},
        ).status_code
        == 403
    )

    cap_resp = client.put(
        f"/api/production/capacities/{target_date}",
        headers=prod_headers,
        json={"max_units": 30, "max_batches": 2, "notes": "Four principal"},
    )
    assert cap_resp.status_code == 200
    assert cap_resp.json()["max_units"] == 30

    # Affectation à un utilisateur commercial refusée
    bad_op = client.post(
        "/api/production/batches",
        headers=prod_headers,
        json={
            "production_date": target_date,
            "slot": "matin",
            "product_id": product_id,
            "assigned_user_id": comm_user_id,
            "planned_quantity": 10,
        },
    )
    assert bad_op.status_code == 400

    # Création nominale avec 4 étapes par défaut
    batch_resp = client.post(
        "/api/production/batches",
        headers=prod_headers,
        json={
            "production_date": target_date,
            "slot": "matin",
            "product_id": product_id,
            "assigned_user_id": prod_user_id,
            "planned_quantity": 20,
            "priority": 1,
        },
    )
    assert batch_resp.status_code == 201, batch_resp.text
    batch = batch_resp.json()
    assert batch["status"] == "planifiee"
    assert batch["progress_percent"] == 0.0
    assert len(batch["steps"]) == 4
    assert batch["assigned_user_name"] == "Chef Pâtissier"

    # Dépassement de capacité bloqué en 409
    over_resp = client.post(
        "/api/production/batches",
        headers=prod_headers,
        json={
            "production_date": target_date,
            "slot": "apres_midi",
            "product_id": product_id,
            "assigned_user_id": prod_user_id,
            "planned_quantity": 15,
        },
    )
    assert over_resp.status_code == 409

    # Un opérateur production non admin ne peut pas forcer le dépassement
    force_denied = client.post(
        "/api/production/batches",
        headers=prod_headers,
        json={
            "production_date": target_date,
            "slot": "apres_midi",
            "product_id": product_id,
            "assigned_user_id": prod_user_id,
            "planned_quantity": 15,
            "force_over_capacity": True,
        },
    )
    assert force_denied.status_code == 403

    # Un administrateur peut forcer explicitement le dépassement
    force_ok = client.post(
        "/api/production/batches",
        headers=admin_headers,
        json={
            "production_date": target_date,
            "slot": "apres_midi",
            "product_id": product_id,
            "assigned_user_id": prod_user_id,
            "planned_quantity": 15,
            "force_over_capacity": True,
        },
    )
    assert force_ok.status_code == 201


def test_production_batch_steps_lifecycle_and_daily_summary(client):
    """Vérifie l'avancement étape par étape, la clôture, les garde-fous et la synthèse."""
    admin_headers = _admin_headers(client)
    prod_user_id, prod_headers = _create_staff_user(
        client, admin_headers, "boulanger@bakery-atelier.com", "Maître Boulanger", ["production"]
    )
    product_id = _seed_product(client, admin_headers, "steps")
    target_date = "2026-12-11"

    client.put(
        f"/api/production/capacities/{target_date}",
        headers=admin_headers,
        json={"max_units": 50, "max_batches": 5},
    )

    create_resp = client.post(
        "/api/production/batches",
        headers=prod_headers,
        json={
            "production_date": target_date,
            "slot": "matin",
            "product_id": product_id,
            "assigned_user_id": prod_user_id,
            "planned_quantity": 25,
            "steps": [
                {"title": "Pétrissage", "estimated_minutes": 25},
                {"title": "Cuisson au four", "estimated_minutes": 30},
            ],
        },
    )
    assert create_resp.status_code == 201
    batch = create_resp.json()
    batch_id = batch["id"]
    step1_id = batch["steps"][0]["id"]
    step2_id = batch["steps"][1]["id"]

    # Démarrer l'étape 1 démarre automatiquement la fournée
    step1_start = client.patch(
        f"/api/production/batches/{batch_id}/steps/{step1_id}",
        headers=prod_headers,
        json={"status": "en_cours"},
    )
    assert step1_start.status_code == 200
    assert step1_start.json()["status"] == "en_cours"
    assert step1_start.json()["started_at"] is not None

    # Terminer l'étape 1 porte l'avancement à 50 %
    step1_done = client.patch(
        f"/api/production/batches/{batch_id}/steps/{step1_id}",
        headers=prod_headers,
        json={"status": "terminee", "notes": "Pâte homogène"},
    )
    assert step1_done.status_code == 200
    assert step1_done.json()["progress_percent"] == 50.0

    # Impossible de clôturer la fournée tant que l'étape 2 n'est pas terminée
    early_close = client.post(
        f"/api/production/batches/{batch_id}/status",
        headers=prod_headers,
        json={"status": "terminee", "produced_quantity": 24, "waste_quantity": 1},
    )
    assert early_close.status_code == 400

    # Terminer l'étape 2 puis clôturer la fournée
    step2_done = client.patch(
        f"/api/production/batches/{batch_id}/steps/{step2_id}",
        headers=prod_headers,
        json={"status": "terminee"},
    )
    assert step2_done.status_code == 200
    assert step2_done.json()["progress_percent"] == 100.0

    close_resp = client.post(
        f"/api/production/batches/{batch_id}/status",
        headers=prod_headers,
        json={"status": "terminee", "produced_quantity": 24, "waste_quantity": 1},
    )
    assert close_resp.status_code == 200
    closed = close_resp.json()
    assert closed["status"] == "terminee"
    assert closed["produced_quantity"] == 24
    assert closed["waste_quantity"] == 1
    assert closed["completed_at"] is not None

    # Aucune modification ultérieure autorisée sur une fournée terminée
    assert (
        client.patch(
            f"/api/production/batches/{batch_id}",
            headers=prod_headers,
            json={"priority": 5},
        ).status_code
        == 400
    )
    assert (
        client.patch(
            f"/api/production/batches/{batch_id}/steps/{step2_id}",
            headers=prod_headers,
            json={"notes": "Trop tard"},
        ).status_code
        == 400
    )

    # Synthèse journalière et charge opérateur
    summary_resp = client.get(
        f"/api/production/planning/daily-summary?production_date={target_date}",
        headers=prod_headers,
    )
    assert summary_resp.status_code == 200
    summary = summary_resp.json()
    assert summary["has_capacity_limit"] is True
    assert summary["planned_units"] == 25
    assert summary["produced_units"] == 24
    assert summary["waste_units"] == 1
    assert summary["remaining_units_capacity"] == 25
    assert summary["utilization_percent"] == 50.0
    assert summary["completed_batches"] == 1
    assert len(summary["operator_workloads"]) == 1
    assert summary["operator_workloads"][0]["operator_name"] == "Maître Boulanger"
    assert summary["operator_workloads"][0]["completed_batches"] == 1


def test_generate_batches_from_active_orders_is_idempotent(client):
    """Vérifie la génération automatique depuis commandes actives et la libération par annulation."""
    admin_headers = _admin_headers(client)
    prod1 = _seed_product(client, admin_headers, "gen1")
    prod2 = _seed_product(client, admin_headers, "gen2")
    target_date = (date.today() + timedelta(days=5)).isoformat()

    # Création d'une commande invitée confirmée pour la date cible
    order_resp = client.post(
        "/api/orders/guest",
        json={
            "guest_first_name": "Client",
            "guest_last_name": "Planning",
            "guest_phone": "+2250701020399",
            "reception_mode": "retrait",
            "requested_datetime": f"{target_date}T10:00:00Z",
            "items": [
                {"product_id": prod1, "quantity": 6},
                {"product_id": prod2, "quantity": 4},
            ],
        },
    )
    assert order_resp.status_code == 201
    order_id = order_resp.json()["id"]

    confirm_resp = client.patch(
        f"/api/orders/{order_id}/status",
        headers=admin_headers,
        json={"status": "confirmee"},
    )
    assert confirm_resp.status_code == 200

    # Première génération : 2 fournées créées
    gen1 = client.post(
        "/api/production/planning/generate-from-orders",
        headers=admin_headers,
        json={"production_date": target_date, "slot": "matin"},
    )
    assert gen1.status_code == 201, gen1.text
    data1 = gen1.json()
    assert data1["created_count"] == 2
    assert data1["skipped_products_count"] == 0
    assert sorted(b["planned_quantity"] for b in data1["batches"]) == [4, 6]

    # Deuxième génération : idempotente (0 nouvelle fournée)
    gen2 = client.post(
        "/api/production/planning/generate-from-orders",
        headers=admin_headers,
        json={"production_date": target_date, "slot": "matin"},
    )
    assert gen2.status_code == 201
    assert gen2.json()["created_count"] == 0
    assert gen2.json()["skipped_products_count"] == 2

    # Annuler une fournée permet de la replanifier proprement
    batch_to_cancel = data1["batches"][0]["id"]
    cancel_resp = client.post(
        f"/api/production/batches/{batch_to_cancel}/status",
        headers=admin_headers,
        json={"status": "annulee", "notes": "Reporté"},
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "annulee"

    gen3 = client.post(
        "/api/production/planning/generate-from-orders",
        headers=admin_headers,
        json={"production_date": target_date, "slot": "apres_midi"},
    )
    assert gen3.status_code == 201
    assert gen3.json()["created_count"] == 1
    assert gen3.json()["skipped_products_count"] == 1
