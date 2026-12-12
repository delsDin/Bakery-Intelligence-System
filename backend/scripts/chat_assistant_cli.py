"""Interface CLI interactive complète pour tester l'assistant WhatsApp (Lots 1 à 5).

Utilise directement la base de données locale (local_whatsapp_test.db si présent,
sinon DATABASE_URL de backend/.env) et passe par le pipeline réel du module
assistants_whatsapp :
- Discussion client, date obligatoire, personnalisation, localisation GPS, mémoire
  persistante, base de connaissances Markdown et photos produits.
- Escalade humaine avec silence 10 h et reprise manuelle (/atelier rendre).
- Conversation libre du personnel sans /atelier, commandes /atelier et mode /commande.
- Tests locaux multimédias : /gps, /image <fichier> [légende] et /audio <fichier>.

Exemples d'utilisation depuis le dossier backend :
    .venv/bin/python scripts/chat_assistant_cli.py
    .venv/bin/python scripts/chat_assistant_cli.py --phone +22997123456 --name "Amina Diallo"
    .venv/bin/python scripts/chat_assistant_cli.py --no-meta
"""

from __future__ import annotations

import argparse
import mimetypes
import os
from pathlib import Path
import re
import secrets
import sys
from typing import Any

from sqlalchemy import delete

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _configure_database_env(db_url: str | None) -> str:
    """Configure DATABASE_URL avant le chargement de SQLAlchemy."""
    if db_url:
        os.environ["DATABASE_URL"] = db_url
        return db_url
    if not os.environ.get("DATABASE_URL"):
        local_sqlite = BACKEND_DIR / "local_whatsapp_test.db"
        if local_sqlite.exists():
            default_url = f"sqlite:///{local_sqlite}"
            os.environ["DATABASE_URL"] = default_url
            return default_url
    return os.environ.get("DATABASE_URL", "backend/.env")


def _print_banner(
    phone: str,
    customer_name: str,
    staff_label: str | None,
    status_info: dict[str, Any],
) -> None:
    """Affiche l'en-tête de session CLI et les commandes disponibles."""
    print("=" * 72)
    print("Test interactif de l'assistant WhatsApp (Bakery Intelligence System)")
    role_info = f" | Personnel reconnu : {staff_label}" if staff_label else " | Profil : Client"
    print(f"Numéro simulé : {customer_name} ({phone}){role_info}")
    print(
        f"Mode actif : {status_info['active_mode']} | "
        f"LLM principal : {status_info['primary_provider']} | "
        f"LLM : {status_info['whatsapp_llm_enabled']}"
    )
    print("Commandes CLI :")
    print("- /status : état des moteurs, fournisseurs vision et profil")
    print("- /reset : effacer panier, mémoire, historique et escalade active")
    print("- /gps <lat> <lon> [libellé] : simuler un partage de localisation WhatsApp")
    print("- /image <chemin> [légende] : tester la lecture multimodale d'une image")
    print("- /audio <chemin> : tester la transcription Groq Whisper d'un audio")
    print("- /commande ... /fin : mode commande personnel (si numéro personnel)")
    print("- /quit : quitter")
    print("=" * 72)


def _reset_customer_state(session_factory: Any, customer_id: int) -> dict[str, int]:
    """Réinitialise sessions, historique persistant, escalades, file et préférences du numéro testé."""
    from app.models import (
        AssistantConversationMessage,
        AssistantHumanHandoff,
        AssistantSession,
        Customer,
        WhatsAppInboundMessage,
    )

    with session_factory() as db:
        r_sess = db.execute(delete(AssistantSession).where(AssistantSession.customer_id == customer_id))
        r_msgs = db.execute(
            delete(AssistantConversationMessage).where(AssistantConversationMessage.customer_id == customer_id)
        )
        r_handoff = db.execute(
            delete(AssistantHumanHandoff).where(AssistantHumanHandoff.customer_id == customer_id)
        )
        r_queue = db.execute(
            delete(WhatsAppInboundMessage).where(WhatsAppInboundMessage.customer_id == customer_id)
        )
        cust = db.get(Customer, customer_id)
        if cust is not None:
            cust.preferences = None
        db.commit()
        return {
            "sessions": int(getattr(r_sess, "rowcount", 0) or 0),
            "messages": int(getattr(r_msgs, "rowcount", 0) or 0),
            "handoffs": int(getattr(r_handoff, "rowcount", 0) or 0),
            "queue": int(getattr(r_queue, "rowcount", 0) or 0),
        }


def _format_meta(reply: dict[str, Any]) -> str:
    """Formate les métadonnées techniques d'une réponse pour le débogage."""
    data = reply.get("data") or {}
    parts = [f"intent={reply.get('intent', 'inconnu')}"]
    if data.get("engine_used"):
        parts.append(f"engine={data['engine_used']}")
    if data.get("llm_provider"):
        parts.append(f"provider={data['llm_provider']}")
    if data.get("llm_action"):
        parts.append(f"action={data['llm_action']}")
    if data.get("state"):
        parts.append(f"state={data['state']}")
    if data.get("escalated"):
        parts.append("escalated=True")
    if data.get("fallback_reason"):
        parts.append(f"fallback={data['fallback_reason']}")
    return "[" + " | ".join(parts) + "]"


_SENSITIVE_TOKEN_RE = re.compile(r"\b(?:Bearer\s+[A-Za-z0-9._-]+|gsk_[A-Za-z0-9]+|sk-[A-Za-z0-9-]+)\b")


def _write_terminal(text: str) -> None:
    """Écrit la sortie interactive sur le terminal en masquant d'éventuels jetons ou clés API."""
    sanitized = _SENSITIVE_TOKEN_RE.sub("[REDACTED]", text)
    payload = f"{sanitized}\n".encode("utf-8", errors="replace")
    os.write(sys.stdout.fileno(), payload)


def _display_reply(reply: dict[str, Any], show_meta: bool) -> None:
    """Affiche proprement la réponse texte, les photos produits éventuelles et les métadonnées."""
    answer_text = str(reply.get("answer") or "")
    _write_terminal(f"\nAssistant >\n{answer_text}")
    media_images = (reply.get("data") or {}).get("media_images") or []
    if isinstance(media_images, list):
        for img in media_images:
            if isinstance(img, dict) and img.get("url"):
                cap = f" ({img['caption']})" if img.get("caption") else ""
                _write_terminal(f"[PHOTO PRODUIT] {img['url']}{cap}")
    if show_meta:
        _write_terminal(_format_meta(reply))


def _dispatch_webhook_msg(
    session_factory: Any,
    wa_phone: str,
    contact_name: str,
    msg_obj: dict[str, Any],
) -> list[dict[str, Any]]:
    """Exécute le pipeline complet whatsapp_service.process_incoming_webhook en mode synchrone."""
    from app.core.config import settings
    from app.modules.assistants_whatsapp import whatsapp_service

    old_debounce = settings.WHATSAPP_DEBOUNCE_SECONDS
    settings.WHATSAPP_DEBOUNCE_SECONDS = 0.0
    try:
        payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": "cli",
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "contacts": [{"wa_id": wa_phone.lstrip("+"), "profile": {"name": contact_name}}],
                                "messages": [
                                    {
                                        "from": wa_phone.lstrip("+"),
                                        "id": f"wamid.cli.{secrets.token_hex(6)}",
                                        **msg_obj,
                                    }
                                ],
                            },
                        }
                    ],
                }
            ],
        }
        with session_factory() as db:
            return whatsapp_service.process_incoming_webhook(db=db, payload=payload, background_tasks=None)
    finally:
        settings.WHATSAPP_DEBOUNCE_SECONDS = old_debounce


def run_cli(phone: str, name: str, show_meta: bool = True, db_url: str | None = None) -> None:
    """Lance la boucle interactive de conversation avec l'assistant."""
    active_db = _configure_database_env(db_url)

    from app.core.database import SessionLocal
    from app.modules.assistants_whatsapp import (
        escalation_service,
        llm_orchestrator,
        media_service,
        whatsapp_service,
    )

    with SessionLocal() as db:
        customer = whatsapp_service.get_or_create_whatsapp_customer(
            db=db,
            wa_phone=phone,
            contact_name=name,
        )
        customer_id = customer.id
        customer_phone = customer.phone
        customer_full_name = f"{customer.first_name} {customer.last_name}".strip()
        staff_user = whatsapp_service._resolve_active_staff_by_phone(db, customer_phone)
        staff_label = (
            f"{staff_user.full_name} ({', '.join(sorted(staff_user.role_codes))})"
            if staff_user is not None
            else None
        )
        status_info = llm_orchestrator.get_engine_status(db)

    print(f"Base utilisée : {active_db}")
    _print_banner(customer_phone, customer_full_name, staff_label, status_info)

    while True:
        try:
            user_input = input("\nVous > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nFin de la session de test.")
            break

        if not user_input:
            continue

        lower_cmd = user_input.lower()
        if lower_cmd in ("/quit", "/exit", "quit", "exit"):
            print("Fin de la session de test.")
            break

        if lower_cmd == "/status":
            with SessionLocal() as db:
                st = llm_orchestrator.get_engine_status(db)
            print("\nAssistant [STATUT] >")
            print(f"- Mode actif : {st['active_mode']}")
            print(f"- LLM activé : {st['whatsapp_llm_enabled']}")
            print(f"- Fournisseur principal : {st['primary_provider']}")
            print(f"- Ordre de bascule : {', '.join(st['fallback_order'])}")
            for prov, info in st["providers"].items():
                print(
                    f"- {prov} : configuré={info['configured']}, "
                    f"modèle={info['model'] or 'non défini'}, "
                    f"vision={info.get('supports_vision', False)}, circuit={info['state']}"
                )
            continue

        if lower_cmd == "/reset":
            counts = _reset_customer_state(SessionLocal, customer_id)
            print(
                f"\nRéinitialisation terminée : {counts['sessions']} session(s), "
                f"{counts['messages']} message(s), {counts['handoffs']} escalade(s) effacé(s)."
            )
            continue

        # Simulation localisation GPS : /gps <lat> <lon> [libellé]
        if lower_cmd.startswith("/gps "):
            parts = user_input.split(maxsplit=3)
            if len(parts) < 3:
                print("\nUsage : /gps <latitude> <longitude> [libellé]")
                continue
            try:
                lat = float(parts[1])
                lon = float(parts[2])
            except ValueError:
                print("\nLatitude ou longitude invalide.")
                continue
            label = parts[3].strip() if len(parts) > 3 else ""
            replies = _dispatch_webhook_msg(
                SessionLocal,
                customer_phone,
                name,
                {"type": "location", "location": {"latitude": lat, "longitude": lon, "name": label}},
            )
            if not replies:
                continue
            else:
                for rep in replies:
                    _display_reply(rep, show_meta)
            continue

        # Simulation image locale : /image <chemin> [légende]
        if lower_cmd.startswith("/image "):
            parts = user_input.split(maxsplit=2)
            img_path = Path(parts[1]).expanduser()
            caption = parts[2].strip() if len(parts) > 2 else ""
            if not img_path.is_file():
                print(f"\nFichier introuvable : {img_path}")
                continue
            mime, _ = mimetypes.guess_type(str(img_path))
            img_bytes = img_path.read_bytes()
            with SessionLocal() as db:
                cust = whatsapp_service.get_or_create_whatsapp_customer(db, customer_phone, name)
                rep = llm_orchestrator.answer_whatsapp_customer_image(
                    db=db,
                    customer=cust,
                    image_bytes=img_bytes,
                    mime_type=mime or "image/jpeg",
                    caption=caption,
                )
            _display_reply(rep, show_meta)
            continue

        # Simulation audio local : /audio <chemin>
        if lower_cmd.startswith("/audio "):
            parts = user_input.split(maxsplit=1)
            audio_path = Path(parts[1].strip()).expanduser()
            if not audio_path.is_file():
                print(f"\nFichier introuvable : {audio_path}")
                continue
            mime, _ = mimetypes.guess_type(str(audio_path))
            ok, transcribed, err = media_service.transcribe_audio_groq(
                audio_path.read_bytes(),
                mime_type=mime or "audio/ogg",
            )
            if not ok or not transcribed:
                with SessionLocal() as db:
                    cust = whatsapp_service.get_or_create_whatsapp_customer(db, customer_phone, name)
                    esc = escalation_service.escalate_to_human(
                        db=db,
                        customer=cust,
                        reason=f"echec_transcription_audio ({err or 'erreur'})",
                        message=f"[AUDIO CLI non transcrit : {audio_path.name}]",
                    )
                _display_reply(
                    {
                        "intent": "audio_transcription_failed",
                        "answer": (
                            "Nous n'arrivons pas à transcrire votre message audio. "
                            "Un membre de l'atelier a été notifié et va prendre le relais rapidement."
                        ),
                        "data": {"error": err, **esc},
                    },
                    show_meta,
                )
                continue
            print(f"[AUDIO TRANSCRIT] {transcribed}")
            replies = _dispatch_webhook_msg(
                SessionLocal,
                customer_phone,
                name,
                {"type": "text", "text": {"body": transcribed}},
            )
            if not replies:
                continue
            else:
                for rep in replies:
                    _display_reply(rep, show_meta)
            continue

        # Message texte normal (passe par tout le pipeline : staff libre, /atelier, /commande, handoff, client)
        replies = _dispatch_webhook_msg(
            SessionLocal,
            customer_phone,
            name,
            {"type": "text", "text": {"body": user_input}},
        )
        if not replies:
            continue
        for rep in replies:
            _display_reply(rep, show_meta)


def main() -> None:
    """Point d'entrée CLI."""
    parser = argparse.ArgumentParser(
        description="Interface CLI complète pour tester la conversation avec l'assistant WhatsApp."
    )
    parser.add_argument(
        "--phone",
        default="+22997000001",
        help="Numéro de téléphone simulé pour la conversation (défaut : +22997000001).",
    )
    parser.add_argument(
        "--name",
        default="Client Test",
        help="Nom affiché lors de la création du client de test (défaut : Client Test).",
    )
    parser.add_argument(
        "--no-meta",
        action="store_true",
        help="Masque la ligne de métadonnées techniques (intent, engine, provider, action).",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="URL de base de données (par défaut : local_whatsapp_test.db si présent, sinon DATABASE_URL de .env).",
    )
    args = parser.parse_args()
    run_cli(phone=args.phone, name=args.name, show_meta=not args.no_meta, db_url=args.db)


if __name__ == "__main__":
    main()
