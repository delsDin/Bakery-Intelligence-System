"""Tests du client httpx unifié, des templates WhatsApp 24 h et du verrouillage uv.lock.

Couvre les reprises bornées de post_json (retry sur 5xx, arrêt immédiat sur 4xx),
la construction des payloads templates Meta, la bascule automatique sur erreur
Meta 131047, la détection de la fenêtre de 24 h dans notification_service et la
présence de uv.lock dans le build Docker et la CI.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.core import http_client
from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import AssistantSession, Customer, NotificationChannel
from app.modules.assistants_whatsapp import whatsapp_service
from app.modules.customers import notification_service

PROJECT_ROOT = Path(__file__).resolve().parents[3]


@contextmanager
def _test_db():
    gen = app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        yield db
    finally:
        try:
            next(gen)
        except StopIteration:
            pass


def test_http_client_post_json_retries_transient_errors_and_stops_on_4xx(monkeypatch):
    """Vérifie la reprise sur 503 et l'arrêt sans reprise sur 400."""
    responses: list[tuple[int, dict[str, Any]]] = [
        (503, {"error": "temporaire"}),
        (200, {"id": "tx-ok-1"}),
    ]
    calls = 0

    class _FakeResp:
        def __init__(self, status_code: int, body: dict[str, Any]) -> None:
            self.status_code = status_code
            self._body = body

        def json(self) -> dict[str, Any]:
            return self._body

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def post(self, url: str, json: dict[str, Any], headers: dict[str, str]):
            nonlocal calls
            code, body = responses[min(calls, len(responses) - 1)]
            calls += 1
            return _FakeResp(code, body)

    monkeypatch.setattr(http_client.httpx, "Client", _FakeClient)
    monkeypatch.setattr(http_client.time, "sleep", lambda _s: None)

    ok, code, parsed, err = http_client.post_json("https://api.example.com/v1", payload={"a": 1}, max_retries=2)
    assert ok is True
    assert code == 200
    assert parsed == {"id": "tx-ok-1"}
    assert err is None
    assert calls == 2

    # Erreur 400 non réessayée
    responses = [(400, {"error": "bad_request"})]
    calls = 0
    ok2, code2, _parsed2, err2 = http_client.post_json("https://api.example.com/v1", payload={"a": 1}, max_retries=3)
    assert ok2 is False
    assert code2 == 400
    assert err2 == "HTTP 400"
    assert calls == 1


def test_whatsapp_template_payload_and_auto_fallback_on_meta_131047(monkeypatch):
    """Vérifie le payload template Meta et la bascule automatique sur erreur 131047."""
    payload = whatsapp_service.build_whatsapp_template_payload(
        phone="+22997001122",
        template_name="order_status_update",
        body_params=["Commande prête", "Votre gâteau vous attend"],
        language_code="fr",
    )
    assert payload["messaging_product"] == "whatsapp"
    assert payload["to"] == "22997001122"
    assert payload["type"] == "template"
    assert payload["template"]["name"] == "order_status_update"
    assert payload["template"]["language"] == {"code": "fr"}
    assert len(payload["template"]["components"][0]["parameters"]) == 2

    sent_payloads: list[dict[str, Any]] = []

    def _fake_post_json(url: str, *, payload: dict[str, Any], headers=None, timeout_seconds=10.0, max_retries=2):
        sent_payloads.append(payload)
        if payload.get("type") == "text":
            return False, 400, {"error": {"code": 131047, "message": "Re-engagement message"}}, "HTTP 400"
        return True, 200, {"messages": [{"id": "wamid.TEMPLATE_OK_1"}]}, None

    monkeypatch.setattr(settings, "WHATSAPP_ENABLED", True)
    monkeypatch.setattr(settings, "WHATSAPP_ACCESS_TOKEN", "token-test")
    monkeypatch.setattr(settings, "WHATSAPP_PHONE_NUMBER_ID", "123456789")
    monkeypatch.setattr(settings, "WHATSAPP_TEMPLATE_ORDER_UPDATE", "order_status_update")
    monkeypatch.setattr(whatsapp_service, "post_json", _fake_post_json)

    ok, wamid, err = whatsapp_service.dispatch_whatsapp_http(
        phone="+22997001122",
        message="Votre commande est prête",
        template_params=["Commande prête", "Votre commande est prête"],
    )
    assert ok is True
    assert wamid == "wamid.TEMPLATE_OK_1"
    assert err is None
    assert [p["type"] for p in sent_payloads] == ["text", "template"]


def test_proactive_whatsapp_notification_uses_template_outside_24h_window_and_lockfile_present(client, monkeypatch):
    """Vérifie le choix automatique template vs texte selon la fenêtre 24 h et la présence de uv.lock."""
    monkeypatch.setattr(settings, "WHATSAPP_ENABLED", True)
    monkeypatch.setattr(settings, "WHATSAPP_ACCESS_TOKEN", "token-test")
    monkeypatch.setattr(settings, "WHATSAPP_PHONE_NUMBER_ID", "123456789")
    monkeypatch.setattr(settings, "WHATSAPP_TEMPLATE_ORDER_UPDATE", "order_status_update")

    dispatched: list[str] = []
    monkeypatch.setattr(
        whatsapp_service,
        "dispatch_whatsapp_template_http",
        lambda **kwargs: (dispatched.append("template") or True, "wamid.TPL_24H", None),
    )
    monkeypatch.setattr(
        whatsapp_service,
        "dispatch_whatsapp_http",
        lambda *args, **kwargs: (dispatched.append("text") or True, "wamid.TXT_24H", None),
    )

    with _test_db() as db:
        customer = Customer(first_name="Koffi", last_name="Test", phone="+22997112233")
        db.add(customer)
        db.commit()
        db.refresh(customer)

        # Aucune session WhatsApp récente -> envoi direct en mode template
        n1 = notification_service.send_notification(
            db,
            channel=NotificationChannel.WHATSAPP,
            title="Suivi commande",
            message="Votre commande est prête",
            customer=customer,
        )
        assert n1.status == "envoye"
        assert n1.external_message_id == "wamid.TPL_24H"
        assert dispatched == ["template"]

        # Avec session WhatsApp active (< 24 h) -> envoi texte libre autorisé
        db.add(
            AssistantSession(
                customer_id=customer.id,
                channel="whatsapp",
                expires_at=datetime.now(timezone.utc) + timedelta(hours=12),
            )
        )
        db.commit()

        n2 = notification_service.send_notification(
            db,
            channel=NotificationChannel.WHATSAPP,
            title="Suivi commande",
            message="Livreur en route",
            customer=customer,
        )
        assert n2.status == "envoye"
        assert n2.external_message_id == "wamid.TXT_24H"
        assert dispatched == ["template", "text"]

    # Vérification du verrouillage des dépendances
    assert (PROJECT_ROOT / "backend" / "uv.lock").exists()
    dockerfile = (PROJECT_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "uv sync --frozen --no-dev" in dockerfile
    ci_yml = (PROJECT_ROOT / ".github" / "workflows" / "backend-ci.yml").read_text(encoding="utf-8")
    assert "uv sync --frozen --extra dev" in ci_yml

