"""Tests de l'observabilité opérationnelle, du suivi d'erreurs et de l'infrastructure CI/edge.

Vérifie l'endpoint /api/system/metrics (RBAC admin, compteurs HTTP, taux 5xx,
disque média et WebSockets), l'initialisation optionnelle de Sentry avec
send_default_pii=False, le durcissement du Caddyfile, le docker-compose de
production et le workflow GitHub Actions.
"""

from pathlib import Path
from types import SimpleNamespace

from app.core import observability
from app.core.config import settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _admin_headers(client) -> dict[str, str]:
    return _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)


def test_operational_metrics_endpoint_rbac_and_counters(client):
    """Vérifie le contrôle RBAC et l'exactitude des métriques /api/system/metrics."""
    observability.operational_metrics.reset()
    admin_headers = _admin_headers(client)

    # Création d'un compte commercial non admin -> accès refusé (403)
    user_resp = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "email": "obs.comm@bakery-atelier.com",
            "full_name": "Commercial Obs",
            "password": "Password123!",
            "role_codes": ["commercial"],
        },
    )
    assert user_resp.status_code == 201
    comm_headers = _login_staff(client, "obs.comm@bakery-atelier.com", "Password123!")

    assert client.get("/api/system/metrics", headers=comm_headers).status_code == 403

    # Génère quelques requêtes 2xx et 4xx puis une erreur 5xx enregistrée
    assert client.get("/health").status_code == 200
    assert client.get("/api/products/999999").status_code == 404
    observability.operational_metrics.record_request(status_code=500, duration_ms=12.5, path="/api/test-500")

    metrics_resp = client.get("/api/system/metrics", headers=admin_headers)
    assert metrics_resp.status_code == 200, metrics_resp.text
    data = metrics_resp.json()

    assert data["http_requests_total"] >= 4
    assert data["http_2xx_total"] >= 2
    assert data["http_4xx_total"] >= 2
    assert data["http_5xx_total"] >= 1
    assert data["error_rate_5xx_pct"] > 0.0
    assert data["last_5xx_path"] == "/api/test-500"
    assert data["last_5xx_at"] is not None
    assert data["active_websocket_connections"] == 0
    assert data["media_disk_free_bytes"] > 0
    assert data["uptime_seconds"] >= 0.0


def test_optional_sentry_initialization_and_capture(monkeypatch):
    """Vérifie l'activation conditionnelle de Sentry avec send_default_pii=False."""
    monkeypatch.setattr(settings, "SENTRY_DSN", "")
    assert observability.init_error_tracking() is False
    assert observability.is_error_tracking_active() is False

    init_calls: list[dict[str, object]] = []
    captured: list[Exception] = []

    class _FakeScope:
        def __init__(self) -> None:
            self.extras: dict[str, object] = {}

        def set_extra(self, key: str, value: object) -> None:
            self.extras[key] = value

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    fake_sdk = SimpleNamespace(
        init=lambda **kwargs: init_calls.append(kwargs),
        push_scope=lambda: _FakeScope(),
        capture_exception=lambda exc: captured.append(exc),
    )

    monkeypatch.setattr(settings, "SENTRY_DSN", "https://public@sentry.example.com/1")
    monkeypatch.setattr(observability.importlib, "import_module", lambda _name: fake_sdk)
    try:
        assert observability.init_error_tracking() is True
        assert observability.is_error_tracking_active() is True
        assert len(init_calls) == 1
        assert init_calls[0]["send_default_pii"] is False
        assert init_calls[0]["dsn"] == "https://public@sentry.example.com/1"

        err = RuntimeError("erreur test")
        observability.capture_exception(err, context={"request_id": "req-1"})
        assert captured == [err]
    finally:
        monkeypatch.setattr(settings, "SENTRY_DSN", "")
        observability.init_error_tracking()


def test_edge_caddyfile_prod_compose_ci_and_smoke_script_present():
    """Vérifie la présence et les directives clés de Caddyfile, Compose, CI et smoke check."""
    caddyfile = (PROJECT_ROOT / "deployment" / "reverse-proxy" / "Caddyfile").read_text(encoding="utf-8")
    assert "format json" in caddyfile
    assert "roll_size" in caddyfile
    assert "-Server" in caddyfile
    assert "max_size 10MB" in caddyfile
    assert "handle_path /media/*" in caddyfile
    assert "try_files {path} /index.html" in caddyfile

    compose_prod = (PROJECT_ROOT / "deployment" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "media_data_prod:/srv/media:ro" in compose_prod
    assert "caddy_logs:/var/log/caddy" in compose_prod
    assert "frontend_dist:/srv/frontend:ro" in compose_prod

    ci_workflow = (PROJECT_ROOT / ".github" / "workflows" / "backend-ci.yml").read_text(encoding="utf-8")
    assert "uvx pyright" in ci_workflow
    assert "alembic upgrade head" in ci_workflow
    assert "alembic check" in ci_workflow
    assert "alembic downgrade base" in ci_workflow
    assert "pytest -v" in ci_workflow

    smoke_script = PROJECT_ROOT / "deployment" / "scripts" / "preprod_smoke_check.sh"
    assert smoke_script.exists()
    content = smoke_script.read_text(encoding="utf-8")
    assert "/health" in content
    assert "/api/system/metrics" in content

