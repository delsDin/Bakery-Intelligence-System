"""Interface CLI interactive pour tester l'assistant conversationnel WhatsApp en local.

Ce script n'altère aucun fichier métier existant. Il utilise directement la base
de données configurée dans backend/.env et appelle l'orchestrateur hybride
(LLM multi-fournisseurs + assistant métier intégré) ainsi que les commandes
personnel (/atelier, /staff).

Exemples d'utilisation depuis le dossier backend :
    .venv/bin/python scripts/chat_assistant_cli.py
    .venv/bin/python scripts/chat_assistant_cli.py --phone +22997123456 --name "Amina Diallo"
    .venv/bin/python scripts/chat_assistant_cli.py --no-meta
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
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


def _print_banner(phone: str, customer_name: str, status_info: dict[str, Any]) -> None:
    """Affiche l'en-tête de session CLI et les commandes locales disponibles."""
    print("=" * 68)
    print("Test interactif de l'assistant WhatsApp (Bakery Intelligence System)")
    print(f"Client simulé : {customer_name} ({phone})")
    print(
        f"Mode actif : {status_info['active_mode']} | "
        f"LLM principal : {status_info['primary_provider']} | "
        f"LLM activé : {status_info['whatsapp_llm_enabled']} | "
        f"Métier activé : {status_info['whatsapp_rule_assistant_enabled']}"
    )
    print("Commandes CLI : /status (état moteurs), /reset (effacer mémoire/panier), /quit (quitter)")
    print("Commandes atelier : /atelier <commande> ou /staff <commande>")
    print("=" * 68)


def _reset_customer_sessions(session_factory: Any, customer_id: int) -> int:
    """Supprime les sessions conversationnelles et la mémoire glissante du client de test."""
    from app.models import AssistantSession

    with session_factory() as db:
        result = db.execute(
            delete(AssistantSession).where(
                AssistantSession.customer_id == customer_id,
                AssistantSession.channel == "whatsapp",
            )
        )
        db.commit()
        return int(getattr(result, "rowcount", 0) or 0)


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
    if data.get("fallback_reason"):
        parts.append(f"fallback={data['fallback_reason']}")
    return "[" + " | ".join(parts) + "]"


def run_cli(phone: str, name: str, show_meta: bool = True, db_url: str | None = None) -> None:
    """Lance la boucle interactive de conversation avec l'assistant."""
    active_db = _configure_database_env(db_url)

    from app.core.database import SessionLocal
    from app.modules.assistants_whatsapp import llm_orchestrator, whatsapp_service

    with SessionLocal() as db:
        customer = whatsapp_service.get_or_create_whatsapp_customer(
            db=db,
            wa_phone=phone,
            contact_name=name,
        )
        customer_id = customer.id
        customer_phone = customer.phone
        customer_full_name = f"{customer.first_name} {customer.last_name}".strip()
        status_info = llm_orchestrator.get_engine_status(db)

    print(f"Base utilisée : {active_db}")
    _print_banner(customer_phone, customer_full_name, status_info)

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
            print(f"- Assistant métier activé : {st['whatsapp_rule_assistant_enabled']}")
            print(f"- Fournisseur principal : {st['primary_provider']}")
            print(f"- Ordre de bascule : {', '.join(st['fallback_order'])}")
            for prov, info in st["providers"].items():
                print(
                    f"- {prov} : configuré={info['configured']}, "
                    f"modèle={info['model'] or 'non défini'}, circuit={info['state']}"
                )
            continue

        if lower_cmd == "/reset":
            deleted = _reset_customer_sessions(SessionLocal, customer_id)
            print(f"\nSession réinitialisée ({deleted} entrée(s) supprimée(s) : panier et mémoire effacés).")
            continue

        with SessionLocal() as db:
            customer = whatsapp_service.get_or_create_whatsapp_customer(
                db=db,
                wa_phone=customer_phone,
                contact_name=name,
            )
            is_staff, staff_cmd = whatsapp_service._extract_staff_command(user_input)
            if is_staff:
                reply: dict[str, Any] | None = whatsapp_service._handle_whatsapp_staff_command(
                    db=db,
                    wa_phone=customer.phone,
                    command_text=staff_cmd,
                )
            else:
                reply = llm_orchestrator.answer_whatsapp_customer_hybrid(
                    db=db,
                    question=user_input,
                    customer=customer,
                )

        if reply is None:
            print("\nAssistant > (Aucune réponse automatique : les deux moteurs sont désactivés.)")
            continue

        print(f"\nAssistant >\n{reply['answer']}")
        if show_meta:
            print(_format_meta(reply))


def main() -> None:
    """Point d'entrée CLI."""
    parser = argparse.ArgumentParser(
        description="Interface CLI pour tester la conversation avec l'assistant WhatsApp."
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
