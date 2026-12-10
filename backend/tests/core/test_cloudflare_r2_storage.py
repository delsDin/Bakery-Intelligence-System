"""Tests complets de l'intégration Cloudflare R2 (stockage unifié, photo modèle sur mesure, catalogue et fichiers .md)."""

import hashlib
import hmac
from io import BytesIO
import json

from PIL import Image

from app.core import storage_service
from app.core.config import settings
from app.modules.assistants_whatsapp import llm_orchestrator, media_service


class _FakeR2Body:
    def __init__(self, data: bytes):
        self._data = data

    def read(self) -> bytes:
        return self._data


class _FakeR2Client:
    """Simule un bucket S3 Cloudflare R2 en mémoire pour les tests."""

    def __init__(self):
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str = "", CacheControl: str = ""):
        self.objects[(Bucket, Key)] = (Body, ContentType)
        return {"ETag": "fake"}

    def get_object(self, *, Bucket: str, Key: str):
        if (Bucket, Key) not in self.objects:
            raise KeyError((Bucket, Key))
        return {"Body": _FakeR2Body(self.objects[(Bucket, Key)][0])}

    def delete_object(self, *, Bucket: str, Key: str):
        self.objects.pop((Bucket, Key), None)
        return {}

    def list_objects_v2(self, *, Bucket: str, Prefix: str = ""):
        return {
            "Contents": [
                {"Key": k} for (b, k) in sorted(self.objects) if b == Bucket and k.startswith(Prefix)
            ],
        }


def _enable_fake_r2(monkeypatch) -> _FakeR2Client:
    fake = _FakeR2Client()
    monkeypatch.setattr(settings, "R2_ENABLED", True)
    monkeypatch.setattr(settings, "R2_ACCOUNT_ID", "acc123")
    monkeypatch.setattr(settings, "R2_ACCESS_KEY_ID", "key123")
    monkeypatch.setattr(settings, "R2_SECRET_ACCESS_KEY", "sec123")
    monkeypatch.setattr(settings, "R2_BUCKET_NAME", "bakery-media")
    monkeypatch.setattr(settings, "R2_PRIVATE_BUCKET_NAME", "bakery-private")
    monkeypatch.setattr(settings, "R2_PUBLIC_BASE_URL", "https://pub-test.r2.dev")
    monkeypatch.setattr(storage_service, "_get_r2_client", lambda: fake)
    return fake


def _make_png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (40, 40), color=(220, 80, 100)).save(buf, format="PNG")
    return buf.getvalue()


def _sign_body(raw_body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_storage_service_local_and_r2_modes(tmp_path, monkeypatch):
    """Vérifie le fonctionnement dual du service de stockage (local par défaut et Cloudflare R2 S3)."""
    monkeypatch.setattr(settings, "R2_ENABLED", False)
    monkeypatch.setattr(settings, "MEDIA_DIR", str(tmp_path))

    local_url = storage_service.upload_bytes(b"hello-local", key="custom_orders/1/test.png", content_type="image/png")
    assert local_url == "/media/custom_orders/1/test.png"
    assert storage_service.get_bytes("custom_orders/1/test.png") == b"hello-local"
    assert "custom_orders/1/test.png" in storage_service.list_keys("custom_orders")
    assert storage_service.delete_object(local_url) is True
    assert storage_service.get_bytes("custom_orders/1/test.png") is None

    fake = _enable_fake_r2(monkeypatch)
    r2_url = storage_service.upload_bytes(b"hello-r2", key="products/cake.webp", content_type="image/webp")
    assert r2_url == "https://pub-test.r2.dev/products/cake.webp"
    assert ("bakery-media", "products/cake.webp") in fake.objects
    assert storage_service.get_bytes("products/cake.webp") == b"hello-r2"
    assert storage_service.delete_object(r2_url) is True
    assert ("bakery-media", "products/cake.webp") not in fake.objects

    priv_url = storage_service.upload_bytes(b"secret-img", key="custom_orders/2/cake.webp", content_type="image/webp", private=True)
    assert priv_url == "/api/media/private/custom_orders/2/cake.webp"
    assert ("bakery-private", "custom_orders/2/cake.webp") in fake.objects
    assert storage_service.get_bytes("custom_orders/2/cake.webp", private=True) == b"secret-img"
    assert storage_service.delete_object(priv_url, private=True) is True
    assert ("bakery-private", "custom_orders/2/cake.webp") not in fake.objects


def test_whatsapp_custom_order_archives_reference_image_on_r2(client, monkeypatch):
    """Vérifie qu'une photo modèle WhatsApp est archivée sur R2 et rattachée à la commande sur mesure."""
    fake_r2 = _enable_fake_r2(monkeypatch)
    llm_orchestrator.llm_circuit_breaker.reset()
    secret = "wa-r2-custom-img"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.0)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={
            "whatsapp_llm_enabled": True,
            "whatsapp_llm_primary_provider": "gemini",
            "whatsapp_llm_fallback_order": "gemini",
        },
    )

    monkeypatch.setattr(
        media_service,
        "download_whatsapp_media",
        lambda media_id, *, expected_kind, timeout_seconds=15.0: (True, _make_png(), "image/png", None),
    )

    def _mock_llm(provider, *, system_prompt, user_message, timeout_seconds=8.0, history=None, image_data=None):
        if image_data is not None:
            return (
                True,
                {
                    "action": "chat",
                    "reply": "Superbe gâteau cœur ! Souhaitez-vous que je lance la commande sur mesure ?",
                },
                None,
            )
        if "oui je le veux" in user_message.lower():
            return (
                True,
                {
                    "action": "start_custom_order",
                    "custom_product_name": "Gâteau cœur sur mesure",
                    "custom_specifications": "Gâteau cœur glaçage blanc, 8 parts",
                    "reception_mode": "retrait",
                    "requested_date": "demain 14h",
                    "customer_name": "Amina Diallo",
                    "use_same_phone": True,
                },
                None,
            )
        return True, {"action": "confirm_order"}, None

    monkeypatch.setattr(llm_orchestrator, "call_llm_provider", _mock_llm)

    def _send(msg_obj: dict) -> dict:
        payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "contacts": [{"wa_id": "22997110022", "profile": {"name": "Amina"}}],
                                "messages": [{"from": "22997110022", **msg_obj}],
                            }
                        }
                    ]
                }
            ]
        }
        raw = json.dumps(payload).encode("utf-8")
        resp = client.post(
            "/api/webhooks/whatsapp",
            content=raw,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign_body(raw, secret)},
        )
        assert resp.status_code == 200
        return resp.json()["replies"][0]

    # 1. Envoi photo modèle -> archivée dans le bucket privé Cloudflare R2
    r_img = _send({"type": "image", "image": {"id": "img-r2-1", "caption": "Vous faites ce gâteau ?"}})
    ref_url = r_img["data"]["reference_image_url"]
    assert ref_url.startswith("/api/media/private/custom_orders/")
    assert any(b == "bakery-private" and k.startswith("custom_orders/") for (b, k) in fake_r2.objects)

    # Accès refusé sans authentification, autorisé pour le personnel connecté
    assert client.get(ref_url).status_code == 401
    priv_resp = client.get(ref_url, headers=admin_headers)
    assert priv_resp.status_code == 200
    assert priv_resp.headers["content-type"] == "image/png"

    # 2. Lancement commande sur mesure (one-shot -> awaiting_confirmation) puis confirmation
    r_start = _send({"type": "text", "text": {"body": "Oui je le veux"}})
    assert r_start["intent"] == "order_awaiting_confirmation"
    r_conf = _send({"type": "text", "text": {"body": "Oui"}})
    assert r_conf["intent"] == "order_created"
    order_id = r_conf["data"]["order_id"]

    # 3. Vérification de reference_image_url sur l'OrderItem via l'API commandes
    order_out = client.get(f"/api/orders/{order_id}", headers=admin_headers).json()
    assert order_out["items"][0]["reference_image_url"] == ref_url


def test_catalog_upload_and_assistant_md_sync_with_r2(client, monkeypatch):
    """Vérifie l'upload photo produit sur R2 et la synchronisation R2 des fichiers Markdown."""
    fake_r2 = _enable_fake_r2(monkeypatch)
    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)

    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Cat R2", "slug": "cat-r2"}
    ).json()["id"]
    prod_id = client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Éclair R2", "slug": "eclair-r2", "base_price": "2500.00"},
    ).json()["id"]

    up = client.post(
        f"/api/media/products/{prod_id}/image",
        headers=admin_headers,
        files={"file": ("eclair.png", _make_png(), "image/png")},
    )
    assert up.status_code == 201
    url = up.json()["url"]
    assert url.startswith("https://pub-test.r2.dev/products/")
    assert any(b == "bakery-media" and k.startswith("products/") and k.endswith(".webp") for (b, k) in fake_r2.objects)

    # Synchro fichier Markdown assistant vers le bucket privé R2
    from app.modules.assistants_whatsapp.assistant_router import ASSISTANT_MODULE_DIR, sync_assistant_files_from_r2

    test_md = ASSISTANT_MODULE_DIR / "knowledge" / "test_r2_sync_tmp.md"
    try:
        put_resp = client.put(
            "/api/assistant/files/knowledge/test_r2_sync_tmp.md",
            headers=admin_headers,
            json={"content": "Titre: Test R2\nContenu persistant."},
        )
        assert put_resp.status_code == 200
        assert ("bakery-private", "assistant_files/knowledge/test_r2_sync_tmp.md") in fake_r2.objects

        # Simulation redémarrage conteneur vierge : on supprime localement puis on resynchronise depuis R2
        test_md.unlink()
        assert not test_md.exists()
        synced = sync_assistant_files_from_r2()
        assert synced >= 1
        assert test_md.exists()
        assert "Contenu persistant." in test_md.read_text(encoding="utf-8")
    finally:
        if test_md.exists():
            test_md.unlink()


def test_r2_private_fail_closed_and_continuation_pagination(monkeypatch):
    """Vérifie le fail-closed sans R2_PRIVATE_BUCKET_NAME et la pagination NextContinuationToken."""
    import pytest

    _enable_fake_r2(monkeypatch)
    monkeypatch.setattr(settings, "R2_PRIVATE_BUCKET_NAME", "")

    with pytest.raises(RuntimeError, match="R2_PRIVATE_BUCKET_NAME"):
        storage_service.upload_bytes(b"secret", key="proofs/p1.webp", content_type="image/webp", private=True)

    # Pagination multi-pages sur list_objects_v2
    monkeypatch.setattr(settings, "R2_PRIVATE_BUCKET_NAME", "bakery-private")

    class _PagedR2Client:
        def list_objects_v2(self, *, Bucket: str, Prefix: str = "", ContinuationToken: str | None = None):
            if ContinuationToken is None:
                return {
                    "Contents": [{"Key": "gallery/img1.webp", "Size": 100}],
                    "IsTruncated": True,
                    "NextContinuationToken": "tok-2",
                }
            return {
                "Contents": [{"Key": "gallery/img2.webp", "Size": 200}],
                "IsTruncated": False,
            }

    monkeypatch.setattr(storage_service, "_get_r2_client", lambda: _PagedR2Client())
    keys = storage_service.list_keys("gallery")
    assert keys == ["gallery/img1.webp", "gallery/img2.webp"]
    meta = storage_service.list_objects_meta("gallery")
    assert len(meta) == 2


