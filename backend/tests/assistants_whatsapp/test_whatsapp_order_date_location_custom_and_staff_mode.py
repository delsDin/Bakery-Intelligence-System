"""Tests du Lot 3 de l'assistant WhatsApp.

Couvre :
- Date souhaitée obligatoire (sans délai minimum imposé par défaut, réglable par l'admin).
- Localisation précise (rejet d'une commune/département seul, support type='location' GPS,
  sauvegarde et réutilisation de CustomerAddress).
- Options de personnalisation produit (proposition en puces, price_delta, 'non merci').
- Mode /commande ouvert à tout le personnel actif (canal atelier, auteur tracé, /fin).
"""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import secrets

from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import CustomerAddress, Delivery, Order


def _login_staff(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/staff/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _post_wa_raw_msg(client, phone: str, msg_obj: dict, secret: str) -> list[dict]:
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "contacts": [{"wa_id": phone, "profile": {"name": "Client Lot3"}}],
                            "messages": [
                                {
                                    "from": phone,
                                    "id": f"wamid.{secrets.token_hex(6)}",
                                    **msg_obj,
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }
    raw = json.dumps(payload).encode("utf-8")
    sig = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    resp = client.post(
        "/api/webhooks/whatsapp",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["replies"]


def _send_text(client, phone: str, text: str, secret: str) -> dict:
    replies = _post_wa_raw_msg(client, phone, {"type": "text", "text": {"body": text}}, secret)
    assert len(replies) == 1
    return replies[0]


def test_whatsapp_customization_date_vague_address_gps_and_saved_address(client, monkeypatch):
    """Vérifie options de personnalisation, date obligatoire, rejet adresse vague, GPS et adresse enregistrée."""
    secret = "wa-lot3-secret-1"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.0)

    from tests.assistants_whatsapp._llm_test_helpers import enable_mocked_llm_passthrough

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    enable_mocked_llm_passthrough(client, admin_headers, monkeypatch)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={
            "whatsapp_enforce_min_delay": False,
            "min_order_hours": 24,
        },
    )

    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Gateaux Lot3", "slug": "gateaux-lot3"}
    ).json()["id"]
    prod_resp = client.post(
        "/api/products",
        headers=admin_headers,
        json={
            "category_id": cat_id,
            "name": "Gâteau Anniversaire",
            "slug": "gateau-anniv-lot3",
            "base_price": "15000.00",
            "min_prep_hours": 48,
        },
    )
    prod_id = prod_resp.json()["id"]
    opt_resp = client.post(
        f"/api/products/{prod_id}/options",
        headers=admin_headers,
        json={"option_type": "decoration", "name": "Nappage Chocolat", "price_delta": "2500.00"},
    )
    assert opt_resp.status_code == 201, opt_resp.text

    phone = "22997123450"
    # 1. Ajout produit personnalisable -> propose automatiquement les options en puces
    r1 = _send_text(client, phone, "Je veux commander 1 Gâteau Anniversaire", secret)
    assert r1["intent"] == "order_collecting_customization"
    assert "- Gâteau Anniversaire : Nappage Chocolat (+2500 FCFA)" in r1["answer"]

    # 2. Choix d'une option -> prix recalculé (15000 + 2500 = 17500)
    r2 = _send_text(client, phone, "Nappage Chocolat", secret)
    assert r2["intent"] == "order_collecting_delivery"
    assert r2["data"]["subtotal"] == 17500.0

    # 3. Choix livraison -> demande la date souhaitée
    r3 = _send_text(client, phone, "livraison", secret)
    assert r3["intent"] == "order_collecting_date"

    # 4. Date passée refusée
    r4_past = _send_text(client, phone, "2020-01-01 10h", secret)
    assert r4_past["intent"] == "order_collecting_date"
    assert "passée" in r4_past["answer"]

    # 5. Date dans 2 heures acceptée par défaut car whatsapp_enforce_min_delay=False (même si min_prep_hours=48)
    soon = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
    r4_ok = _send_text(client, phone, soon, secret)
    assert r4_ok["intent"] == "order_collecting_address"

    # 6. Adresse trop vague (commune / arrondissement seuls) -> redemande quartier et repère
    r5_vague = _send_text(client, phone, "Cotonou 5e arrondissement", secret)
    assert r5_vague["intent"] == "order_collecting_address"
    assert r5_vague["data"]["address_too_vague"] is True

    # 7. Envoi d'une localisation WhatsApp (type='location') -> acceptée avec coordonnées GPS
    r5_gps = _post_wa_raw_msg(
        client,
        phone,
        {
            "type": "location",
            "location": {
                "latitude": 6.3703,
                "longitude": 2.3912,
                "name": "Cadjehoun",
                "address": "Rue 45, Cadjehoun, Cotonou",
            },
        },
        secret,
    )[0]
    assert r5_gps["intent"] == "order_collecting_customer_name"

    r6 = _send_text(client, phone, "Koffi Mensah", secret)
    assert r6["intent"] == "order_collecting_phone"

    r7 = _send_text(client, phone, "même", secret)
    assert r7["intent"] == "order_awaiting_confirmation"
    assert r7["data"]["total_amount"] == 17500.0
    assert r7["data"]["destination_latitude"] == 6.3703
    assert r7["data"]["destination_longitude"] == 2.3912

    r8 = _send_text(client, phone, "oui", secret)
    assert r8["intent"] == "order_created"
    assert r8["data"]["total_amount"] == 17500.0
    order_id = r8["data"]["order_id"]

    # Vérifier en base : Delivery GPS, CustomerAddress sauvegardée, requested_datetime renseigné
    db_gen = app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        order = db.get(Order, order_id)
        assert order is not None
        assert order.requested_datetime is not None
        assert "Nappage Chocolat" in (order.items[0].options_summary or "")
        delivery = db.scalar(select(Delivery).where(Delivery.order_id == order_id))
        assert delivery is not None
        assert delivery.destination_latitude == 6.3703
        assert delivery.destination_longitude == 2.3912
        saved_addrs = list(
            db.scalars(select(CustomerAddress).where(CustomerAddress.customer_id == order.customer_id)).all()
        )
        assert len(saved_addrs) == 1
    finally:
        db.close()

    # 8. Seconde commande avec 'non merci' pour la personnalisation et réutilisation de l'adresse habituelle
    s1 = _send_text(client, phone, "Je veux commander 1 Gâteau Anniversaire", secret)
    assert s1["intent"] == "order_collecting_customization"
    s2 = _send_text(client, phone, "non merci", secret)
    assert s2["intent"] == "order_collecting_delivery"
    assert s2["data"]["subtotal"] == 15000.0
    s3 = _send_text(client, phone, "livraison", secret)
    assert s3["intent"] == "order_collecting_date"
    s4 = _send_text(client, phone, "demain 15h", secret)
    assert s4["intent"] == "order_collecting_address"
    assert s4["data"]["saved_address"] is not None
    s5 = _send_text(client, phone, "oui", secret)
    assert s5["intent"] == "order_collecting_customer_name"


def test_whatsapp_enforce_min_delay_when_admin_enables_it(client, monkeypatch):
    """Vérifie que le délai minimum est appliqué si l'admin active whatsapp_enforce_min_delay."""
    secret = "wa-lot3-secret-2"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.0)

    from tests.assistants_whatsapp._llm_test_helpers import enable_mocked_llm_passthrough

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    enable_mocked_llm_passthrough(client, admin_headers, monkeypatch)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={
            "whatsapp_enforce_min_delay": True,
            "min_order_hours": 24,
        },
    )
    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Pat Delay", "slug": "pat-delay"}
    ).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Citron", "slug": "tarte-delay", "base_price": "8000.00"},
    )

    phone = "22997123451"
    assert _send_text(client, phone, "Je veux commander 1 Tarte Citron", secret)["intent"] == "order_collecting_delivery"
    assert _send_text(client, phone, "retrait", secret)["intent"] == "order_collecting_date"

    too_soon = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
    r_err = _send_text(client, phone, too_soon, secret)
    assert r_err["intent"] == "order_collecting_date"
    assert "délai minimum" in r_err["answer"].lower()

    valid_later = (datetime.now(timezone.utc) + timedelta(hours=30)).strftime("%Y-%m-%d %H:%M")
    r_ok = _send_text(client, phone, valid_later, secret)
    assert r_ok["intent"] == "order_collecting_customer_name"


def test_staff_commande_mode_for_any_active_staff_and_fin(client, monkeypatch):
    """Vérifie le mode /commande ouvert à tout le personnel actif (ex. livreur) avec auteur tracé et /fin."""
    secret = "wa-lot3-secret-3"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.0)

    from tests.assistants_whatsapp._llm_test_helpers import enable_mocked_llm_passthrough

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    enable_mocked_llm_passthrough(client, admin_headers, monkeypatch)
    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Pat StaffCmd", "slug": "pat-staffcmd"}
    ).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Citron", "slug": "tarte-staffcmd", "base_price": "8000.00"},
    )
    # Compte livreur (tout le personnel actif doit pouvoir utiliser /commande)
    staff_resp = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "full_name": "Livreur Commande",
            "email": "livreur.cmd@bakery-atelier.com",
            "phone": "+22997777701",
            "password": "Password123!",
            "role_codes": ["livreur"],
        },
    )
    assert staff_resp.status_code == 201
    staff_id = staff_resp.json()["id"]

    # Un non-personnel ne peut pas utiliser /commande
    denied = _send_text(client, "22997000099", "/commande", secret)
    assert denied["intent"] == "staff_unauthorized"

    # Le livreur active /commande (fonctionne même avec l'assistant métier désactivé par défaut)
    staff_phone = "22997777701"
    r1 = _send_text(client, staff_phone, "/commande", secret)
    assert r1["intent"] == "staff_ordering_started"

    r2 = _send_text(client, staff_phone, "+22997554433 Fatou Koffi", secret)
    assert r2["intent"] == "staff_ordering_customer_selected"

    r3 = _send_text(client, staff_phone, "2 Tarte Citron", secret)
    assert r3["intent"] == "order_collecting_delivery"
    assert r3["data"]["staff_ordering_mode"] is True

    r4 = _send_text(client, staff_phone, "retrait", secret)
    assert r4["intent"] == "order_collecting_date"

    # Nom et téléphone du client final sont déjà pré-remplis -> passe directement à la confirmation
    r5 = _send_text(client, staff_phone, "demain 14h", secret)
    assert r5["intent"] == "order_awaiting_confirmation"
    assert r5["data"]["recipient_name"] == "Fatou Koffi"

    r6 = _send_text(client, staff_phone, "oui", secret)
    assert r6["intent"] == "order_created"
    assert r6["data"]["channel"] == "atelier"
    order_id = r6["data"]["order_id"]

    db_gen = app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        order = db.get(Order, order_id)
        assert order is not None
        assert order.created_by_user_id == staff_id
        assert order.channel.value == "atelier"
    finally:
        db.close()

    r7 = _send_text(client, staff_phone, "/fin", secret)
    assert r7["intent"] == "staff_ordering_ended"


def test_map_link_extraction_ssrf_guard_and_confirmation_before_saving(client, monkeypatch):
    """Vérifie l'allowlist SSRF, l'extraction d'adresse+GPS depuis un lien Maps et la confirmation client."""
    from app.modules.assistants_whatsapp import location_service

    # 1. Garde-fou SSRF strict
    assert location_service.is_allowed_map_url("https://maps.app.goo.gl/1DZrNjm2pRTam7UPA") is True
    assert location_service.is_allowed_map_url("https://www.google.com/maps/place/Cadjehoun/@6.37,2.39,17z") is True
    assert location_service.is_allowed_map_url("http://127.0.0.1:8000/maps") is False
    assert location_service.is_allowed_map_url("https://evil.example.com/maps") is False
    assert location_service.is_allowed_map_url("https://www.google.com/search?q=test") is False

    # 2. Extraction directe depuis une URL Google Maps complète
    lat, lon, place = location_service.extract_coords_and_place_from_url(
        "https://www.google.com/maps/place/Pharmacie+Menontin/@6.37451,2.39124,17z/data=!3d6.37451!4d2.39124"
    )
    assert lat == 6.37451
    assert lon == 2.39124
    assert place == "Pharmacie Menontin"

    # 3. Flux complet WhatsApp : lien Maps -> proposition -> 'non' (sans annuler) -> nouveau lien -> 'oui' -> enregistré
    secret = "wa-lot3-maps-secret"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.0)

    from tests.assistants_whatsapp._llm_test_helpers import enable_mocked_llm_passthrough

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    enable_mocked_llm_passthrough(client, admin_headers, monkeypatch)
    cat_id = client.post(
        "/api/categories", headers=admin_headers, json={"name": "Pat Maps", "slug": "pat-maps"}
    ).json()["id"]
    client.post(
        "/api/products",
        headers=admin_headers,
        json={"category_id": cat_id, "name": "Tarte Citron", "slug": "tarte-maps", "base_price": "8000.00"},
    )

    monkeypatch.setattr(
        location_service,
        "resolve_map_link",
        lambda raw_text: {
            "resolved": True,
            "url": "https://maps.app.goo.gl/1DZrNjm2pRTam7UPA",
            "resolved_url": "https://www.google.com/maps/place/Pharmacie+Menontin/@6.37451,2.39124,17z",
            "latitude": 6.37451,
            "longitude": 2.39124,
            "address": "Pharmacie Menontin, Cotonou",
        },
    )

    phone = "22997123499"
    assert _send_text(client, phone, "Je veux commander 1 Tarte Citron", secret)["intent"] == "order_collecting_delivery"
    assert _send_text(client, phone, "livraison", secret)["intent"] == "order_collecting_date"
    assert _send_text(client, phone, "demain 14h", secret)["intent"] == "order_collecting_address"

    # Envoi du lien Maps -> demande confirmation avant d'enregistrer
    r_extract = _send_text(client, phone, "https://maps.app.goo.gl/1DZrNjm2pRTam7UPA", secret)
    assert r_extract["intent"] == "order_confirming_extracted_address"
    assert "Pharmacie Menontin, Cotonou" in r_extract["answer"]
    assert "6.37451" in r_extract["answer"]

    # Refus ('non') -> ne doit PAS annuler la commande, redemande une adresse
    r_reject = _send_text(client, phone, "non", secret)
    assert r_reject["intent"] == "order_collecting_address"

    # Nouvel envoi + confirmation ('oui') -> enregistre adresse + GPS et passe au nom
    r_extract2 = _send_text(client, phone, "https://maps.app.goo.gl/1DZrNjm2pRTam7UPA", secret)
    assert r_extract2["intent"] == "order_confirming_extracted_address"
    r_confirm = _send_text(client, phone, "oui", secret)
    assert r_confirm["intent"] == "order_collecting_customer_name"

    assert _send_text(client, phone, "Amina Diallo", secret)["intent"] == "order_collecting_phone"
    recap = _send_text(client, phone, "même", secret)
    assert recap["intent"] == "order_awaiting_confirmation"
    assert recap["data"]["address"] == "Pharmacie Menontin, Cotonou"
    assert recap["data"]["destination_latitude"] == 6.37451
    assert recap["data"]["destination_longitude"] == 2.39124


def test_pre_llm_map_link_resolution_in_long_message_without_active_order(client, monkeypatch):
    """Vérifie la résolution d'un lien Maps au milieu d'un long message avant appel LLM (sans commande active)."""
    from app.modules.assistants_whatsapp import llm_orchestrator, location_service

    llm_orchestrator.llm_circuit_breaker.reset()
    secret = "wa-lot3-prellm-maps"
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", secret)
    monkeypatch.setattr(settings, "WHATSAPP_DEBOUNCE_SECONDS", 0.0)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")

    admin_headers = _login_staff(client, settings.DEFAULT_ADMIN_EMAIL, settings.DEFAULT_ADMIN_PASSWORD)
    client.patch(
        "/api/settings",
        headers=admin_headers,
        json={
            "whatsapp_llm_enabled": True,
            "whatsapp_rule_assistant_enabled": False,
            "whatsapp_llm_primary_provider": "gemini",
            "whatsapp_llm_fallback_order": "gemini",
        },
    )

    monkeypatch.setattr(
        location_service,
        "resolve_map_link",
        lambda raw_text: {
            "resolved": True,
            "url": "https://maps.app.goo.gl/1DZrNjm2pRTam7UPA",
            "resolved_url": "https://www.google.com/maps/place/Pharmacie+Menontin/@6.37451,2.39124,17z",
            "latitude": 6.37451,
            "longitude": 2.39124,
            "address": "Pharmacie Menontin, Cotonou",
        },
    )

    seen_prompts: list[str] = []

    def _mock_llm(
        provider: str,
        *,
        system_prompt: str,
        user_message: str,
        timeout_seconds: float = 8.0,
        history: list[dict[str, str]] | None = None,
    ):
        seen_prompts.append(system_prompt)
        return True, {
            "action": "chat",
            "reply": "Oui, nous livrons bien vers Pharmacie Menontin à Cotonou !",
        }, None

    monkeypatch.setattr(llm_orchestrator, "call_llm_provider", _mock_llm)

    long_msg = (
        "Bonjour l'atelier, j'organise un anniversaire samedi prochain et je voudrais savoir "
        "si vous pouvez livrer à cette adresse : https://maps.app.goo.gl/1DZrNjm2pRTam7UPA "
        "et quels sont vos frais de livraison ?"
    )
    rep = _send_text(client, "22997123500", long_msg, secret)
    assert rep["intent"] == "llm_direct_reply"
    assert "Pharmacie Menontin, Cotonou" in seen_prompts[0]
    assert "6.37451" in seen_prompts[0]
    assert "Pharmacie Menontin" in rep["answer"]


def test_extract_coords_from_google_maps_search_and_query_variants():
    """Vérifie l'extraction GPS sur les URLs /maps/search/<lat>,+<lon> et ?q=<lat>,+<lon>."""
    from app.modules.assistants_whatsapp.location_service import extract_coords_and_place_from_url

    lat, lon, label = extract_coords_and_place_from_url(
        "https://www.google.com/maps/search/6.363138,+2.407909?entry=tts&g_ep=abc"
    )
    assert lat == 6.363138
    assert lon == 2.407909
    assert label is None

    lat2, lon2, _ = extract_coords_and_place_from_url(
        "https://www.google.com/maps/place/6.363138,%202.407909"
    )
    assert lat2 == 6.363138
    assert lon2 == 2.407909

    lat3, lon3, _ = extract_coords_and_place_from_url(
        "https://maps.google.com/?q=6.363138,+2.407909"
    )
    assert lat3 == 6.363138
    assert lon3 == 2.407909




