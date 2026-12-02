"""Tests du moteur modulaire, des permissions par module, de la rétention et d'OpenAPI.

Vérifie l'activation/désactivation à la carte des modules et de leurs
dépendances, l'option commande invité, le registre décentralisé de permissions,
la politique de conservation (simulation et purge), la porte de maturité des
données ML et la complétude documentaire/OpenAPI de chaque module.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core.config import settings
from app.core.database import get_db
from app.core.modules import module_registry
from app.main import app
from app.models import (
    BehaviorEventType,
    Notification,
    NotificationChannel,
    UserBehaviorEvent,
)


def _admin_headers(client) -> dict[str, str]:
    resp = client.post(
        "/api/auth/staff/login",
        json={
            "email": settings.DEFAULT_ADMIN_EMAIL,
            "password": settings.DEFAULT_ADMIN_PASSWORD,
        },
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_modules_discovery_and_dynamic_toggle(client):
    """Vérifie la découverte publique des modules, la désactivation dynamique et les dépendances."""
    admin_headers = _admin_headers(client)

    # 1. Par défaut tous les 14 modules sont actifs
    pub = client.get("/api/modules")
    assert pub.status_code == 200
    body = pub.json()
    assert len(body["modules"]) == 14
    assert all(body["modules"].values())
    assert body["features"]["guest_checkout"] is True

    manifest_resp = client.get("/api/modules/manifest", headers=admin_headers)
    assert manifest_resp.status_code == 200
    assert len(manifest_resp.json()) == 14

    # 2. Désactivation dynamique de modules optionnels + cascade de dépendance + protection core
    prev_disabled = settings.DISABLED_MODULES
    prev_guest = settings.FEATURE_GUEST_CHECKOUT
    try:
        settings.DISABLED_MODULES = "tracking,production_inventory,core_auth,orders"
        settings.FEATURE_GUEST_CHECKOUT = False

        pub_after = client.get("/api/modules").json()
        # Les modules obligatoires restent actifs
        assert pub_after["modules"]["core_auth"] is True
        assert pub_after["modules"]["orders"] is True
        # Les modules désactivés et leurs dépendants sont inactifs
        assert pub_after["modules"]["tracking"] is False
        assert pub_after["modules"]["production_inventory"] is False
        assert pub_after["modules"]["procurement_finance"] is False
        assert pub_after["features"]["guest_checkout"] is False

        # Les routes d'un module désactivé retournent 404
        ev_resp = client.post(
            "/api/tracking/events",
            json={"session_id": "sess-disabled", "event_type": "page_view", "page_path": "/"},
        )
        assert ev_resp.status_code == 404

        sup_resp = client.get("/api/suppliers", headers=admin_headers)
        assert sup_resp.status_code == 404

        guest_resp = client.post(
            "/api/orders/guest",
            json={
                "guest_first_name": "Test",
                "guest_last_name": "Guest",
                "guest_phone": "+22997000011",
                "items": [{"product_id": 1, "quantity": 1}],
            },
        )
        assert guest_resp.status_code == 404
    finally:
        settings.DISABLED_MODULES = prev_disabled
        settings.FEATURE_GUEST_CHECKOUT = prev_guest


def test_decentralized_module_permissions_and_enforcement(client):
    """Vérifie la déclaration des permissions par module et leur application par rôle."""
    admin_headers = _admin_headers(client)

    all_perms = client.get("/api/users/permissions", headers=admin_headers)
    assert all_perms.status_code == 200
    perms_list = all_perms.json()
    declared_modules = {p["module"] for p in perms_list}
    assert {"core_auth", "orders", "payments", "tracking", "analytics_ml"}.issubset(declared_modules)

    tracking_perms = client.get("/api/users/permissions?module=tracking", headers=admin_headers)
    assert tracking_perms.status_code == 200
    assert [p["code"] for p in tracking_perms.json()] == ["tracking:analytics:read"]

    # Un utilisateur production a orders:read mais pas tracking:analytics:read
    create_prod = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Chef Production",
            "email": "prod.perms@bakery.com",
            "password": "Password123!",
            "role_codes": ["production"],
        },
    )
    assert create_prod.status_code == 201
    prod_login = client.post(
        "/api/auth/staff/login",
        json={"email": "prod.perms@bakery.com", "password": "Password123!"},
    )
    prod_headers = {"Authorization": f"Bearer {prod_login.json()['access_token']}"}

    assert client.get("/api/orders", headers=prod_headers).status_code == 200
    denied = client.get("/api/tracking/analytics/summary", headers=prod_headers)
    assert denied.status_code == 403
    assert "tracking:analytics:read" in denied.json()["detail"]
    assert client.get("/api/modules/manifest", headers=prod_headers).status_code == 403


def test_data_retention_policy_dry_run_and_purge(client):
    """Vérifie la simulation (dry_run) et la purge effective des données anciennes."""
    admin_headers = _admin_headers(client)

    db_gen = app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        old_dt = datetime.now(timezone.utc) - timedelta(days=250)
        recent_dt = datetime.now(timezone.utc) - timedelta(days=2)

        db.add_all(
            [
                UserBehaviorEvent(
                    session_id="old-sess",
                    event_type=BehaviorEventType.PAGE_VIEW,
                    page_path="/old",
                    created_at=old_dt,
                ),
                UserBehaviorEvent(
                    session_id="recent-sess",
                    event_type=BehaviorEventType.PAGE_VIEW,
                    page_path="/recent",
                    created_at=recent_dt,
                ),
                Notification(
                    channel=NotificationChannel.IN_APP,
                    title="Ancienne notif",
                    message="Expiree",
                    created_at=old_dt,
                ),
                Notification(
                    channel=NotificationChannel.IN_APP,
                    title="Recente notif",
                    message="Active",
                    created_at=recent_dt,
                ),
            ]
        )
        db.commit()
    finally:
        db.close()

    # 1. Simulation dry_run=true : détecte sans supprimer
    dry_resp = client.post("/api/audit-logs/retention/run?dry_run=true", headers=admin_headers)
    assert dry_resp.status_code == 200
    dry_body = dry_resp.json()
    assert dry_body["dry_run"] is True
    assert dry_body["affected"]["behavior_events"] == 1
    assert dry_body["affected"]["notifications"] == 1

    # 2. Exécution réelle dry_run=false : purge uniquement l'ancien
    run_resp = client.post("/api/audit-logs/retention/run?dry_run=false", headers=admin_headers)
    assert run_resp.status_code == 200
    run_body = run_resp.json()
    assert run_body["dry_run"] is False
    assert run_body["affected"]["behavior_events"] == 1
    assert run_body["affected"]["notifications"] == 1

    # 3. Nouvelle simulation : plus aucun élément ancien à purger
    after_resp = client.post("/api/audit-logs/retention/run?dry_run=true", headers=admin_headers)
    assert after_resp.status_code == 200
    assert after_resp.json()["affected"]["behavior_events"] == 0
    assert after_resp.json()["affected"]["notifications"] == 0


def test_ml_data_readiness_gate_before_advanced_training(client):
    """Vérifie le contrôle de collecte minimale de données avant entraînement ML avancé."""
    admin_headers = _admin_headers(client)
    resp = client.get("/api/analytics/data-readiness", headers=admin_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["overall_status"] == "collecting_data"
    assert len(data["models"]) == 3
    for model in data["models"]:
        assert model["status"] == "collecting_data"
        assert model["ready"] is False
        assert 0.0 <= model["progress_pct"] <= 100.0


def test_openapi_schema_and_module_documentation_completeness(client):
    """Vérifie la spécification OpenAPI, les manifestes et la présence de la doc de chaque module."""
    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    spec = openapi.json()
    assert spec["info"]["version"] == "1.0.0"
    assert "/api/modules" in spec["paths"]
    assert "/api/orders/guest" in spec["paths"]
    assert "/api/tracking/events" in spec["paths"]
    assert "/api/analytics/data-readiness" in spec["paths"]
    tag_names = {t["name"] for t in spec.get("tags", [])}
    assert {"Modules et Capacités", "Suivi Comportemental", "Commandes", "Promotions"}.issubset(tag_names)

    repo_root = Path(__file__).resolve().parents[2]
    modules_dir = repo_root / "backend" / "app" / "modules"
    for manifest in module_registry.all_manifests():
        mod_path = modules_dir / manifest.name
        assert (mod_path / "manifest.py").is_file()
        assert (mod_path / "permissions.py").is_file()
        assert (mod_path / "README.md").is_file()

    assert (repo_root / "documentation" / "modules" / "TEMPLATE_BESOIN_METIER.md").is_file()
    assert (repo_root / "documentation" / "openapi.json").is_file()

