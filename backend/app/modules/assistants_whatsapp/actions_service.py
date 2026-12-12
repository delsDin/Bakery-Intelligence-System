"""Service de commande conversationnelle client et d'actions confirmées personnel.

Gère les sessions de panier conversationnel multi-étapes (web et WhatsApp)
aboutissant à la création de commandes via order_service, ainsi que le cycle
proposer puis confirmer des modifications effectuées par l'assistant interne
sous contrôle RBAC et journalisation d'audit.
"""

import calendar
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import re
import unicodedata
from typing import Any
from zoneinfo import ZoneInfo

LOCAL_TZ = ZoneInfo("Africa/Porto-Novo")

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AssistantPendingAction,
    AssistantSession,
    AuditLog,
    Customer,
    CustomerAddress,
    DeliveryZone,
    Ingredient,
    Order,
    OrderChannel,
    OrderStatus,
    PendingActionStatus,
    Product,
    ProductOption,
    ReceptionMode,
    ShopSettings,
    StockMovementType,
    User,
)
from app.core.security import normalize_phone
from app.modules.assistants_whatsapp import location_service
from app.modules.production_inventory.schemas import StockMovementCreate
from app.modules.orders.schemas import DeliveryInput, OrderCreate, OrderItemCreate
from app.modules.orders import service as order_service
from app.modules.production_inventory import service as inventory_service

ORDER_REF_RE = re.compile(r"CMD-\d{8}-[A-Z0-9]+", re.IGNORECASE)
NUMBER_RE = re.compile(r"(\d+(?:[.,]\d+)?)")
PHONE_RE = re.compile(r"\+?\d[\d\s\-]{6,18}\d")
PROMO_CODE_RE = re.compile(r"(?:code\s+promo|promo|code)\s+([A-Z0-9_-]{3,32})", re.IGNORECASE)
CANCEL_STRONG_RE = re.compile(r"\b(?:annul(?:e|er|ez|ons|ation)?|stop|abandon(?:ne|ner)?)\b")
CANCEL_NO_RE = re.compile(r"^(?:non(?:\s+merci)?|no|pas\s+maintenant)[.!?\s]*$")
CONFIRM_EXPLICIT_RE = re.compile(r"\b(?:oui|confirme(?:r|z)?|valide(?:r|z)?|ok|d[' ]?accord|daccord)\b")
GPS_TAG_RE = re.compile(r"\[GPS:(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)\]\s*(.*)")
ISO_DATETIME_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[T\s](\d{1,2})(?:[:h](\d{2}))?)?")
FR_DATE_RE = re.compile(r"\b(\d{1,2})[/\-](\d{1,2})(?:[/\-](\d{2,4}))?\b")
DAY_OF_MONTH_RE = re.compile(r"\ble\s+(\d{1,2})\b")
IN_DAYS_RE = re.compile(r"\bdans\s+(\d+|un|une|deux|trois|quatre|cinq|six|sept)\s+jours?\b")
TIME_HINT_RE = re.compile(r"\b(\d{1,2})\s*(?:h|:)\s*(\d{2})?\b")

FRENCH_WEEKDAYS: dict[str, int] = {
    "lundi": 0,
    "mardi": 1,
    "mercredi": 2,
    "jeudi": 3,
    "vendredi": 4,
    "samedi": 5,
    "dimanche": 6,
}

VAGUE_ADMIN_PLACES: frozenset[str] = frozenset(
    {
        # Départements du Bénin
        "alibori",
        "atacora",
        "atlantique",
        "borgou",
        "collines",
        "couffo",
        "donga",
        "littoral",
        "mono",
        "oueme",
        "plateau",
        "zou",
        # Principales communes / villes
        "cotonou",
        "abomey",
        "calavi",
        "porto",
        "novo",
        "parakou",
        "bohicon",
        "ouidah",
        "lokossa",
        "natitingou",
        "kandi",
        "djougou",
        "pobe",
        "seme",
        "podji",
        "kpodji",
        "allada",
        "comé",
        "come",
        "savalou",
        "save",
        "malanville",
        "ketou",
        "benin",
        # Termes administratifs génériques
        "departement",
        "commune",
        "arrondissement",
        "arr",
        "ville",
        "zone",
        "quartier",
        "de",
        "du",
        "la",
        "le",
        "au",
        "en",
        "a",
        "1er",
        "2e",
        "2eme",
        "3e",
        "3eme",
        "4e",
        "4eme",
        "5e",
        "5eme",
        "6e",
        "6eme",
        "7e",
        "7eme",
        "8e",
        "8eme",
        "9e",
        "9eme",
        "10e",
        "10eme",
        "11e",
        "11eme",
        "12e",
        "12eme",
        "13e",
        "13eme",
    }
)

FRENCH_NUMBER_WORDS: dict[str, int] = {
    "un": 1,
    "une": 1,
    "deux": 2,
    "trois": 3,
    "quatre": 4,
    "cinq": 5,
    "six": 6,
    "sept": 7,
    "huit": 8,
    "neuf": 9,
    "dix": 10,
    "onze": 11,
    "douze": 12,
    "treize": 13,
    "quatorze": 14,
    "quinze": 15,
    "seize": 16,
    "vingt": 20,
}

ACTIVE_ORDER_STATES: tuple[str, ...] = (
    "collecting_customization",
    "collecting_delivery",
    "collecting_date",
    "collecting_address",
    "collecting_customer_name",
    "collecting_phone",
    "awaiting_confirmation",
)

DELIVERY_FILLER_WORDS: frozenset[str] = frozenset(
    {
        "je",
        "veux",
        "voudrais",
        "souhaite",
        "prefer",
        "prefere",
        "une",
        "un",
        "la",
        "le",
        "en",
        "de",
        "du",
        "des",
        "pour",
        "par",
        "livraison",
        "livrer",
        "livrez",
        "a",
        "au",
        "aux",
        "svp",
        "merci",
        "oui",
        "domicile",
        "chez",
        "moi",
    }
)


def _normalize(text: str) -> str:
    """Supprime les accents et met la chaîne en minuscules."""
    decomposed = unicodedata.normalize("NFD", text.lower().strip())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _ensure_aware(dt: datetime) -> datetime:
    """Normalise un horodatage naïf en UTC."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _extract_quantity(norm_text: str) -> int | None:
    """Extrait une quantité entière exprimée en chiffres ou en toutes lettres en français."""
    qty_match = NUMBER_RE.search(norm_text)
    if qty_match:
        return max(1, int(float(qty_match.group(1).replace(",", "."))))
    for word, value in FRENCH_NUMBER_WORDS.items():
        if re.search(rf"\b{word}\b", norm_text):
            return value
    return None


def _has_explicit_address(norm_text: str) -> bool:
    """Indique si un message de livraison contient déjà une adresse ou un quartier précis."""
    tokens = [tok for tok in re.findall(r"[a-z0-9]+", norm_text) if tok not in DELIVERY_FILLER_WORDS]
    return any(len(tok) >= 3 for tok in tokens)


def _split_full_name(raw_name: str) -> tuple[str, str]:
    """Découpe un nom complet saisi par le client en (prénom, nom)."""
    cleaned = " ".join(raw_name.strip().split())
    parts = cleaned.split(" ", 1)
    first = parts[0][:100]
    last = parts[1][:100] if len(parts) > 1 else "-"
    return first, last


def _parse_gps_tag(raw_text: str) -> tuple[float | None, float | None, str]:
    """Extrait des coordonnées GPS transmises via [GPS:lat,lon] et le libellé d'adresse associé."""
    match = GPS_TAG_RE.match(raw_text.strip())
    if not match:
        return None, None, raw_text.strip()
    lat = float(match.group(1))
    lon = float(match.group(2))
    label = match.group(3).strip() or f"Position GPS ({lat:.5f}, {lon:.5f})"
    return lat, lon, label


def _is_address_too_vague(raw_addr: str) -> bool:
    """Indique si une adresse ne mentionne qu'un département, une commune ou un arrondissement sans quartier ni repère."""
    lat, lon, cleaned = _parse_gps_tag(raw_addr)
    if lat is not None and lon is not None:
        return False
    norm = _normalize(cleaned)
    tokens = [tok for tok in re.findall(r"[a-z0-9]+", norm) if tok]
    if not tokens:
        return True
    specific_tokens = [tok for tok in tokens if tok not in VAGUE_ADMIN_PLACES and not tok.isdigit()]
    return len(specific_tokens) == 0


def _get_default_customer_address(db: Session, customer_id: int) -> CustomerAddress | None:
    """Retourne l'adresse enregistrée par défaut (ou la plus récente) d'un client."""
    return db.scalar(
        select(CustomerAddress)
        .where(CustomerAddress.customer_id == customer_id)
        .order_by(CustomerAddress.is_default.desc(), CustomerAddress.id.desc())
    )


def _save_customer_address_if_new(db: Session, customer_id: int, address: str, zone_name: str | None = None) -> None:
    """Enregistre l'adresse de livraison dans CustomerAddress si elle n'existe pas déjà."""
    cleaned = address.strip()[:255]
    if len(cleaned) < 4:
        return
    existing = db.scalar(
        select(CustomerAddress).where(
            CustomerAddress.customer_id == customer_id,
            CustomerAddress.street == cleaned,
        )
    )
    if existing is not None:
        return
    has_any = db.scalar(
        select(CustomerAddress.id).where(CustomerAddress.customer_id == customer_id).limit(1)
    )
    db.add(
        CustomerAddress(
            customer_id=customer_id,
            label="Livraison WhatsApp",
            street=cleaned,
            district=zone_name[:120] if zone_name else None,
            city=zone_name[:100] if zone_name else "Cotonou",
            is_default=(has_any is None),
        )
    )


def _get_draft_customizable_options(db: Session, draft: dict[str, Any]) -> list[dict[str, Any]]:
    """Retourne les options de personnalisation actives disponibles pour les produits du panier."""
    result: list[dict[str, Any]] = []
    for item in draft.get("items", []):
        if item.get("product_id") is None:
            continue
        opts = list(
            db.scalars(
                select(ProductOption)
                .where(
                    ProductOption.product_id == item["product_id"],
                    ProductOption.is_active.is_(True),
                )
                .order_by(ProductOption.id.asc())
            ).all()
        )
        if opts:
            result.append(
                {
                    "product_id": item["product_id"],
                    "product_name": item["product_name"],
                    "options": opts,
                }
            )
    return result


def parse_requested_date_text(
    db: Session,
    raw_text: str,
    draft: dict[str, Any],
    channel: str = "whatsapp",
) -> tuple[datetime | None, str | None, str | None]:
    """Analyse une date/heure souhaitée en français et valide les jours fermés et délais configurés.

    Retourne (requested_datetime_utc, requested_slot, error_message).
    """
    now_utc = datetime.now(timezone.utc)
    now = now_utc.astimezone(LOCAL_TZ)
    norm = _normalize(raw_text)
    target_date = None
    hour: int | None = None
    minute: int = 0
    slot_label: str | None = None

    iso_match = ISO_DATETIME_RE.search(raw_text.strip())
    if iso_match:
        try:
            year, month, day = (int(x) for x in iso_match.group(1).split("-"))
            target_date = now.date().replace(year=year, month=month, day=day)
            if iso_match.group(2):
                hour = min(23, max(0, int(iso_match.group(2))))
                minute = min(59, max(0, int(iso_match.group(3) or 0)))
        except ValueError:
            return None, None, "Cette date n'est pas valide. Indiquez par exemple 'demain 14h' ou '15/12 à 16h'."

    if target_date is None:
        fr_match = FR_DATE_RE.search(norm)
        if fr_match:
            day = int(fr_match.group(1))
            month = int(fr_match.group(2))
            year_raw = fr_match.group(3)
            year = int(year_raw) if year_raw else now.year
            if year < 100:
                year += 2000
            try:
                candidate = now.date().replace(year=year, month=month, day=day)
                if not year_raw and candidate < now.date():
                    candidate = candidate.replace(year=now.year + 1)
                target_date = candidate
            except ValueError:
                return None, None, "Cette date n'est pas valide. Indiquez par exemple 'demain 14h' ou '15/12 à 16h'."

    if target_date is None:
        in_days_match = IN_DAYS_RE.search(norm)
        if in_days_match:
            token = in_days_match.group(1)
            delta = int(token) if token.isdigit() else FRENCH_NUMBER_WORDS.get(token, 1)
            target_date = now.date() + timedelta(days=max(1, delta))
        elif "apres-demain" in norm or "apres demain" in norm:
            target_date = now.date() + timedelta(days=2)
        elif "demain" in norm:
            target_date = now.date() + timedelta(days=1)
        elif any(w in norm for w in ("aujourd'hui", "aujourdhui", "ce soir", "cet apres-midi", "ce matin", "maintenant")):
            target_date = now.date()
        else:
            for day_name, wd_idx in FRENCH_WEEKDAYS.items():
                if re.search(rf"\b{day_name}\b", norm):
                    days_ahead = (wd_idx - now.weekday()) % 7
                    if days_ahead == 0:
                        days_ahead = 7
                    target_date = now.date() + timedelta(days=days_ahead)
                    break

    if target_date is None:
        dom_match = DAY_OF_MONTH_RE.search(norm)
        if dom_match:
            day = int(dom_match.group(1))
            try:
                max_day = calendar.monthrange(now.year, now.month)[1]
                if day > max_day:
                    next_month = now.month + 1 if now.month < 12 else 1
                    next_year = now.year if now.month < 12 else now.year + 1
                    candidate = now.date().replace(year=next_year, month=next_month, day=day)
                else:
                    candidate = now.date().replace(day=day)
                    if candidate < now.date():
                        next_month = now.month + 1 if now.month < 12 else 1
                        next_year = now.year if now.month < 12 else now.year + 1
                        candidate = now.date().replace(year=next_year, month=next_month, day=day)
                target_date = candidate
            except ValueError:
                return None, None, "Ce jour du mois n'est pas valide. Indiquez par exemple 'demain 14h' ou 'le 20 à 16h'."

    if target_date is None:
        return None, None, "Je n'ai pas reconnu la date souhaitée. Indiquez par exemple 'demain 15h', 'samedi matin' ou '15/12 à 14h'."

    if hour is None:
        time_match = TIME_HINT_RE.search(norm)
        if time_match:
            hour = min(23, max(0, int(time_match.group(1))))
            minute = min(59, max(0, int(time_match.group(2) or 0)))
            slot_label = f"{hour:02d}h{minute:02d}"
        elif "matin" in norm:
            hour, minute, slot_label = 10, 0, "Matin (10h00)"
        elif "midi" in norm:
            hour, minute, slot_label = 12, 30, "Midi (12h30)"
        elif "apres-midi" in norm or "apres midi" in norm:
            hour, minute, slot_label = 15, 0, "Après-midi (15h00)"
        elif "soir" in norm:
            hour, minute, slot_label = 18, 0, "Soir (18h00)"
        else:
            hour, minute = 12, 0
            slot_label = "12h00"
    else:
        slot_label = f"{hour:02d}h{minute:02d}"

    target_dt_local = datetime(
        target_date.year,
        target_date.month,
        target_date.day,
        hour,
        minute,
        tzinfo=LOCAL_TZ,
    )
    target_dt = target_dt_local.astimezone(timezone.utc)

    if target_dt < now_utc - timedelta(minutes=5):
        return None, None, "Cette date est déjà passée. Merci d'indiquer une date et une heure à venir."

    cfg = db.get(ShopSettings, 1)
    if cfg is not None:
        if cfg.closed_weekdays:
            closed_wds = {
                int(tok.strip())
                for tok in cfg.closed_weekdays.split(",")
                if tok.strip().isdigit()
            }
            if target_date.weekday() in closed_wds:
                return None, None, "L'atelier est fermé ce jour-là. Merci de choisir une autre date."
        if cfg.closed_dates:
            closed_iso = {tok.strip() for tok in cfg.closed_dates.split(",") if tok.strip()}
            if target_date.isoformat() in closed_iso:
                return None, None, f"L'atelier est exceptionnellement fermé le {target_date.isoformat()}. Merci de choisir une autre date."

        # Délai minimum uniquement si l'admin l'a activé explicitement pour WhatsApp
        enforce_delay = bool(cfg.whatsapp_enforce_min_delay) if channel == "whatsapp" else True
        if enforce_delay:
            max_prep = 0
            for item in draft.get("items", []):
                prod = db.get(Product, item["product_id"]) if item.get("product_id") is not None else None
                if prod is not None:
                    max_prep = max(max_prep, int(prod.min_prep_hours or 0))
            required_hours = max(max_prep, int(cfg.min_order_hours or 0))
            earliest = now_utc + timedelta(hours=required_hours)
            if target_dt < earliest:
                earliest_local = earliest.astimezone(LOCAL_TZ)
                return (
                    None,
                    None,
                    f"Un délai minimum de {required_hours}h est requis (disponible à partir du {earliest_local.strftime('%d/%m à %Hh%M')}).",
                )

    return target_dt, slot_label, None


def _recompute_draft_cart(db: Session, draft: dict[str, Any]) -> None:
    """Recalcule le libellé et le sous-total d'un brouillon multi-produits (catalogue et sur mesure)."""
    total = Decimal("0.00")
    parts: list[str] = []
    has_custom = False
    for item in draft["items"]:
        if item.get("product_id") is None or item.get("is_custom"):
            has_custom = True
            specs = str(item.get("custom_specifications") or "").strip()
            item["options_summary"] = specs or "Sur mesure (prix sur devis)"
            label = f"{item['quantity']}x {item['product_name']} (sur mesure)"
            parts.append(label)
            continue
        prod = db.get(Product, item["product_id"])
        unit_price = prod.base_price if prod is not None else Decimal("0.00")
        opt_labels: list[str] = []
        for opt_id in item.get("option_ids") or []:
            opt = db.get(ProductOption, opt_id)
            if opt is not None and opt.is_active:
                unit_price += opt.price_delta
                opt_labels.append(opt.name)
        item["options_summary"] = ", ".join(opt_labels) if opt_labels else None
        total += unit_price * Decimal(item["quantity"])
        label = f"{item['quantity']}x {item['product_name']}"
        if opt_labels:
            label += f" ({', '.join(opt_labels)})"
        parts.append(label)
    draft["has_custom_quote_items"] = has_custom
    draft["subtotal"] = str(total.quantize(Decimal("0.01")))
    draft["summary"] = ", ".join(parts)


def _build_confirmation_reply(session: AssistantSession, draft: dict[str, Any]) -> dict[str, Any]:
    """Construit la réponse récapitulative avant confirmation finale."""
    subtotal = Decimal(str(draft["subtotal"]))
    fee = Decimal(str(draft.get("delivery_fee", "0.00")))
    total = subtotal + fee

    if draft["reception_mode"] == "livraison":
        zone_name = draft.get("zone_name")
        zone_label = (
            f" (zone {zone_name}, frais {float(fee):.0f} FCFA)"
            if zone_name
            else " (frais de livraison à confirmer par l'atelier)"
        )
        addr = draft.get("address")
        addr_label = f" à l'adresse : {addr}" if addr else ""
        mode_desc = f"en livraison{zone_label}{addr_label}"
    else:
        mode_desc = "en retrait à l'atelier"

    date_line = ""
    if draft.get("requested_datetime"):
        try:
            dt_obj = datetime.fromisoformat(str(draft["requested_datetime"])).astimezone(LOCAL_TZ)
            slot_str = f" ({draft['requested_slot']})" if draft.get("requested_slot") else ""
            date_line = f"\nPour le : {dt_obj.strftime('%d/%m/%Y')}{slot_str}."
        except ValueError:
            pass

    contact_parts: list[str] = []
    if draft.get("recipient_name"):
        contact_parts.append(f"Client : {draft['recipient_name']}")
    if draft.get("contact_phone"):
        contact_parts.append(f"Tél : {draft['contact_phone']}")
    if draft.get("promotion_code"):
        contact_parts.append(f"Promo : {draft['promotion_code']}")
    if draft.get("custom_message"):
        contact_parts.append(f"Message : {draft['custom_message']}")
    contact_suffix = f" ({', '.join(contact_parts)})" if contact_parts else ""

    items_lines = "\n".join(
        f"- {it['quantity']}x {it['product_name']}"
        + (f" [{it['options_summary']}]" if it.get("options_summary") else "")
        for it in draft["items"]
    )
    total_line = (
        f"Total : sur devis à confirmer par l'atelier (montant catalogue/livraison actuel : {float(total):.0f} FCFA)."
        if draft.get("has_custom_quote_items")
        else f"Total estimé : {float(total):.0f} FCFA."
    )
    return {
        "assistant": "customer",
        "intent": "order_awaiting_confirmation",
        "answer": (
            f"Récapitulatif de votre commande :\n{items_lines}\n"
            f"Mode : {mode_desc}{contact_suffix}.{date_line}\n"
            f"{total_line}\n"
            "Confirmez-vous cette commande ? (oui / non, ou 'ajouter ...' / 'code promo ...' / nouvelle quantité)"
        ),
        "data": {
            "session_id": session.id,
            "state": "awaiting_confirmation",
            "delivery_fee": float(fee),
            "total_amount": float(total),
            "requested_datetime": draft.get("requested_datetime"),
            "requested_slot": draft.get("requested_slot"),
            "address": draft.get("address"),
            "destination_latitude": draft.get("destination_latitude"),
            "destination_longitude": draft.get("destination_longitude"),
            "recipient_name": draft.get("recipient_name"),
            "contact_phone": draft.get("contact_phone"),
            "promotion_code": draft.get("promotion_code"),
            "custom_message": draft.get("custom_message"),
            "items": draft["items"],
        },
        "suggestions": ["Oui, je confirme", "Non, annuler"],
    }


def _advance_order_draft(
    db: Session,
    session: AssistantSession,
    draft: dict[str, Any],
    customer: Customer,
    channel: str,
) -> dict[str, Any]:
    """Fait avancer la session vers la prochaine information manquante ou le récapitulatif."""
    session.expires_at = datetime.now(timezone.utc) + timedelta(minutes=30)
    customizable = _get_draft_customizable_options(db, draft)
    if customizable and not draft.get("customization_done"):
        session.draft_json = json.dumps(draft)
        session.state = "collecting_customization"
        db.commit()
        opt_lines: list[str] = []
        for entry in customizable:
            for opt in entry["options"]:
                delta = float(opt.price_delta)
                price_txt = f" (+{delta:.0f} FCFA)" if delta > 0 else " (inclus)"
                opt_lines.append(f"- {entry['product_name']} : {opt.name}{price_txt}")
        return {
            "assistant": "customer",
            "intent": "order_collecting_customization",
            "answer": (
                f"J'ai préparé {draft['summary']} ({float(Decimal(draft['subtotal'])):.0f} FCFA). "
                "Souhaitez-vous personnaliser votre commande avec l'une de ces options ?\n"
                + "\n".join(opt_lines)
                + "\n(Indiquez votre choix ou répondez 'non merci' pour la version standard)"
            ),
            "data": {
                "session_id": session.id,
                "state": "collecting_customization",
                "subtotal": float(Decimal(draft["subtotal"])),
                "items": draft["items"],
            },
            "suggestions": ["Non merci", "Annuler"],
        }

    if not draft.get("reception_mode"):
        session.draft_json = json.dumps(draft)
        session.state = "collecting_delivery"
        db.commit()
        price_summary = (
            "prix sur devis à confirmer par l'atelier"
            if draft.get("has_custom_quote_items")
            else f"{float(Decimal(draft['subtotal'])):.0f} FCFA"
        )
        return {
            "assistant": "customer",
            "intent": "order_collecting_delivery",
            "answer": (
                f"Votre panier : {draft['summary']} ({price_summary}). "
                "Souhaitez-vous un retrait à l'atelier ou une livraison ?"
            ),
            "data": {
                "session_id": session.id,
                "state": "collecting_delivery",
                "subtotal": float(Decimal(draft["subtotal"])),
                "has_custom_quote_items": bool(draft.get("has_custom_quote_items")),
                "items": draft["items"],
            },
            "suggestions": ["Retrait à l'atelier", "Livraison", "Annuler"],
        }

    if channel == "whatsapp" and not draft.get("requested_datetime"):
        session.draft_json = json.dumps(draft)
        session.state = "collecting_date"
        db.commit()
        cfg = db.get(ShopSettings, 1)
        slots_hint = (
            f" Créneaux habituels : {cfg.available_slots}."
            if (cfg and cfg.available_slots)
            else ""
        )
        return {
            "assistant": "customer",
            "intent": "order_collecting_date",
            "answer": f"Pour quelle date et quelle heure souhaitez-vous votre commande ?{slots_hint}",
            "data": {"session_id": session.id, "state": "collecting_date"},
            "suggestions": ["Demain 14h", "Annuler"],
        }

    if draft.get("reception_mode") == "livraison" and not draft.get("address"):
        session.draft_json = json.dumps(draft)
        session.state = "collecting_address"
        db.commit()
        saved_addr = _get_default_customer_address(db, customer.id)
        if saved_addr is not None:
            addr_prompt = (
                f"Souhaitez-vous être livré à votre adresse habituelle ({saved_addr.street}) ? "
                "Répondez 'oui' pour la réutiliser, indiquez un autre quartier avec un repère, ou partagez votre localisation WhatsApp."
            )
        else:
            addr_prompt = (
                "Quelle est votre adresse précise de livraison (quartier et repère proche, ou partagez votre localisation WhatsApp) ?"
            )
        return {
            "assistant": "customer",
            "intent": "order_collecting_address",
            "answer": addr_prompt,
            "data": {
                "session_id": session.id,
                "state": "collecting_address",
                "saved_address": saved_addr.street if saved_addr else None,
            },
            "suggestions": ["Oui", "Annuler"] if saved_addr else ["Annuler"],
        }

    if channel == "whatsapp" and not draft.get("recipient_name"):
        session.draft_json = json.dumps(draft)
        session.state = "collecting_customer_name"
        db.commit()
        return {
            "assistant": "customer",
            "intent": "order_collecting_customer_name",
            "answer": "Quel est votre nom et prénom pour enregistrer la commande ?",
            "data": {"session_id": session.id, "state": "collecting_customer_name"},
            "suggestions": ["Annuler"],
        }

    if channel == "whatsapp" and not draft.get("contact_phone"):
        session.draft_json = json.dumps(draft)
        session.state = "collecting_phone"
        db.commit()
        return {
            "assistant": "customer",
            "intent": "order_collecting_phone",
            "answer": (
                f"Quel numéro d'appel souhaitez-vous communiquer pour cette commande ? "
                f"(Répondez 'même' pour utiliser {customer.phone})"
            ),
            "data": {"session_id": session.id, "state": "collecting_phone"},
            "suggestions": ["Même numéro", "Annuler"],
        }

    session.draft_json = json.dumps(draft)
    session.state = "awaiting_confirmation"
    db.commit()
    return _build_confirmation_reply(session, draft)


def _get_active_customer_session(db: Session, customer_id: int, channel: str) -> AssistantSession | None:
    """Retourne la session conversationnelle active et non expirée d'un client."""
    now_utc = datetime.now(timezone.utc)
    now = now_utc.astimezone(LOCAL_TZ)
    session = db.scalar(
        select(AssistantSession)
        .where(
            AssistantSession.customer_id == customer_id,
            AssistantSession.channel == channel,
            AssistantSession.state.in_(ACTIVE_ORDER_STATES),
        )
        .order_by(AssistantSession.id.desc())
    )
    if session is None:
        return None
    if _ensure_aware(session.expires_at) < now:
        session.state = "expired"
        db.commit()
        return None
    return session


def _singularize_token(word: str) -> str:
    """Normalise un mot français au singulier simple pour tolérer les pluriels (ex. tartes -> tarte)."""
    if len(word) >= 5 and word.endswith("aux"):
        return word[:-1]
    if len(word) >= 4 and word.endswith(("s", "x")):
        return word[:-1]
    return word


def _build_product_regex(product_name: str) -> re.Pattern[str]:
    """Construit une expression régulière tolérante au pluriel pour un nom de produit."""
    words = [w for w in re.findall(r"[a-z0-9]+", _normalize(product_name)) if w]
    pattern_parts = [f"{re.escape(_singularize_token(w))}[sx]?" for w in words]
    return re.compile(r"\b" + r"\s+".join(pattern_parts) + r"\b")


def _extract_last_quantity(segment: str) -> int | None:
    """Extrait la dernière quantité (chiffre ou mot français) trouvée dans un segment de texte."""
    matches: list[tuple[int, int]] = []
    for m in NUMBER_RE.finditer(segment):
        try:
            matches.append((m.start(), max(1, int(float(m.group(1).replace(",", "."))))))
        except ValueError:
            continue
    for word, value in FRENCH_NUMBER_WORDS.items():
        for m in re.finditer(rf"\b{word}\b", segment):
            matches.append((m.start(), value))
    if not matches:
        return None
    matches.sort(key=lambda item: item[0])
    return matches[-1][1]


def extract_order_items_from_text(db: Session, norm_text: str) -> list[dict[str, Any]]:
    """Extrait un ou plusieurs produits avec leurs quantités depuis un message client.

    Gère les formulations multi-produits telles que 'Deux Tarte Citron 1 gateau chocolat'
    ou 'J'ai dit deux Tartes Citron et 1 gâteau'.
    """
    products = list(
        db.scalars(
            select(Product).where(Product.is_active.is_(True), Product.is_available.is_(True))
        ).all()
    )
    if not products:
        return []

    raw_spans: list[tuple[int, int, int, Product]] = []
    # 1. Correspondances sur le nom complet (tolérance pluriel)
    for prod in products:
        pattern = _build_product_regex(prod.name)
        for m in pattern.finditer(norm_text):
            raw_spans.append((m.start(), m.end(), 2, prod))

    # 2. Correspondances sur mots significatifs (>= 4 lettres) si non couverts
    for prod in products:
        tokens = [w for w in re.findall(r"[a-z0-9]+", _normalize(prod.name)) if len(w) >= 4]
        for tok in tokens:
            stem = _singularize_token(tok)
            for m in re.finditer(rf"\b{re.escape(stem)}[sx]?\b", norm_text):
                raw_spans.append((m.start(), m.end(), 1, prod))

    # Déduplication par priorité (nom complet puis longueur de span) sans chevauchement
    raw_spans.sort(key=lambda s: (-s[2], -(s[1] - s[0]), s[0]))
    accepted: list[tuple[int, int, Product]] = []
    for start, end, _prio, prod in raw_spans:
        overlaps = any(not (end <= a_start or start >= a_end) for a_start, a_end, _ in accepted)
        if not overlaps:
            accepted.append((start, end, prod))

    if not accepted:
        return []

    accepted.sort(key=lambda s: s[0])
    merged: dict[int, dict[str, Any]] = {}
    order_ids: list[int] = []
    prev_end = 0
    for start, end, prod in accepted:
        prefix = norm_text[prev_end:start]
        qty = _extract_last_quantity(prefix) or 1
        prev_end = end
        if prod.id in merged:
            merged[prod.id]["quantity"] += qty
        else:
            merged[prod.id] = {
                "product_id": prod.id,
                "product_name": prod.name,
                "quantity": qty,
            }
            order_ids.append(prod.id)

    return [merged[pid] for pid in order_ids]


def _clean_customer_name(raw_text: str) -> str:
    """Nettoie les formules d'introduction françaises autour d'un nom saisi par le client."""
    cleaned = " ".join(raw_text.strip().split())
    cleaned = re.sub(
        r"^(?:bonjour[,!\s]*)?(?:mon\s+nom\s+(?:complet\s+)?est|je\s+m['’]appelle|je\s+suis|c['’]est|nom\s*(?:et\s*pr[ée]nom)?\s*:?)\s+",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip(" .,!:")
    return cleaned


def _is_side_info_question(norm_text: str) -> bool:
    """Détecte une question annexe d'information posée pendant une commande en cours."""
    side_markers = (
        "promo",
        "reduction",
        "remise",
        "offre",
        "horaire",
        "ouvert",
        "catalogue",
        "quels sont vos produits",
        "vos produits",
        "quel prix",
        "combien coute",
        "fidelite",
        "recompense",
        "mes commandes",
        "ma commande",
        "suivi",
        "frais de livraison",
        "zones de livraison",
        "parrainage",
    )
    return any(m in norm_text for m in side_markers)


def get_active_order_context(db: Session, customer_id: int, channel: str = "whatsapp") -> dict[str, Any] | None:
    """Retourne un résumé structuré de la session de commande active d'un client, ou None."""
    session = _get_active_customer_session(db, customer_id, channel)
    if session is None:
        return None
    draft = json.loads(session.draft_json)
    return {
        "session_id": session.id,
        "state": session.state,
        "draft": draft,
    }


def get_pending_step_prompt(
    db: Session,
    customer: Customer | None,
    channel: str = "whatsapp",
) -> str | None:
    """Retourne un rappel naturel de l'étape en cours si le client a une commande non finalisée."""
    if customer is None:
        return None
    session = _get_active_customer_session(db, customer.id, channel)
    if session is None:
        return None
    draft = json.loads(session.draft_json)
    summary = draft.get("summary") or "votre panier"
    if session.state == "collecting_customization":
        return f"Pour poursuivre votre commande ({summary}), souhaitez-vous ajouter une option de personnalisation (ou répondez 'non merci') ?"
    if session.state == "collecting_delivery":
        return f"Pour poursuivre votre commande ({summary}), souhaitez-vous un retrait à l'atelier ou une livraison ?"
    if session.state == "collecting_date":
        return f"Pour poursuivre votre commande ({summary}), pour quelle date et heure la souhaitez-vous ?"
    if session.state == "collecting_address":
        return f"Pour poursuivre votre commande ({summary}), quelle est votre adresse précise de livraison ?"
    if session.state == "collecting_customer_name":
        return f"Pour poursuivre votre commande ({summary}), quel est votre nom et prénom ?"
    if session.state == "collecting_phone":
        return (
            f"Pour poursuivre votre commande ({summary}), quel numéro d'appel souhaitez-vous communiquer ? "
            f"(Répondez 'même' pour utiliser {customer.phone})"
        )
    if session.state == "awaiting_confirmation":
        return f"Pour finaliser votre commande ({summary}), répondez 'oui' pour confirmer ou 'non' pour annuler."
    return None


def _find_matching_product(db: Session, norm_text: str) -> Product | None:
    """Recherche le produit actif le plus pertinent cité dans un message client."""
    items = extract_order_items_from_text(db, norm_text)
    if items:
        return db.get(Product, items[0]["product_id"])
    return None


def _process_address_step(
    *,
    db: Session,
    session: AssistantSession,
    draft: dict[str, Any],
    customer: Customer,
    channel: str,
    raw_input: str,
    zone_hint: str = "",
) -> dict[str, Any]:
    """Traite la collecte d'adresse : confirmation d'un lien Maps extrait, résolution de lien, GPS ou texte."""
    norm = _normalize(raw_input)
    if not draft.get("reception_mode"):
        draft["reception_mode"] = "livraison"

    # 1. Confirmation ou refus d'une localisation précédemment extraite d'un lien Maps
    pending_loc = draft.get("pending_location")
    if isinstance(pending_loc, dict) and pending_loc.get("address"):
        if _is_explicit_confirmation(norm):
            confirmed_addr = str(pending_loc["address"])
            draft["address"] = confirmed_addr
            if pending_loc.get("latitude") is not None and pending_loc.get("longitude") is not None:
                draft["destination_latitude"] = float(pending_loc["latitude"])
                draft["destination_longitude"] = float(pending_loc["longitude"])
            draft.pop("pending_location", None)
            zones = list(db.scalars(select(DeliveryZone).where(DeliveryZone.is_active.is_(True))).all())
            norm_addr = _normalize(f"{zone_hint} {confirmed_addr}")
            matched_zone = next((z for z in zones if _normalize(z.name) in norm_addr), None)
            if matched_zone is not None:
                draft["zone_id"] = matched_zone.id
                draft["zone_name"] = matched_zone.name
                draft["delivery_fee"] = str(matched_zone.fee)
            return _advance_order_draft(db, session, draft, customer, channel)

        if CANCEL_NO_RE.match(norm):
            draft.pop("pending_location", None)
            session.draft_json = json.dumps(draft)
            session.state = "collecting_address"
            db.commit()
            return {
                "assistant": "customer",
                "intent": "order_collecting_address",
                "answer": (
                    "D'accord, je n'enregistre pas cette adresse. "
                    "Envoyez un autre lien Maps, partagez votre position GPS ou indiquez votre quartier et un repère."
                ),
                "data": {"session_id": session.id, "state": "collecting_address"},
                "suggestions": ["Annuler"],
            }

    # 2. Réutilisation de l'adresse enregistrée par défaut si le client confirme
    saved_addr = _get_default_customer_address(db, customer.id)
    if saved_addr is not None and (
        _is_explicit_confirmation(norm) or any(w in norm for w in ("meme", "habituelle", "pareil"))
    ):
        draft.pop("pending_location", None)
        draft["address"] = saved_addr.street
        if saved_addr.district:
            zones = list(db.scalars(select(DeliveryZone).where(DeliveryZone.is_active.is_(True))).all())
            matched_zone = next(
                (z for z in zones if _normalize(z.name) in _normalize(saved_addr.district)), None
            )
            if matched_zone is not None:
                draft["zone_id"] = matched_zone.id
                draft["zone_name"] = matched_zone.name
                draft["delivery_fee"] = str(matched_zone.fee)
        return _advance_order_draft(db, session, draft, customer, channel)

    # 3. Extraction automatique depuis un lien Google Maps / OpenStreetMap -> demande confirmation avant enregistrement
    if location_service.extract_allowed_map_url(raw_input) is not None:
        resolved = location_service.resolve_map_link(raw_input)
        if resolved and resolved.get("resolved") and resolved.get("address"):
            draft["pending_location"] = {
                "address": resolved["address"],
                "latitude": resolved.get("latitude"),
                "longitude": resolved.get("longitude"),
                "url": resolved.get("url"),
            }
            session.draft_json = json.dumps(draft)
            session.state = "collecting_address"
            db.commit()
            gps_part = ""
            if resolved.get("latitude") is not None and resolved.get("longitude") is not None:
                gps_part = f" (GPS : {float(resolved['latitude']):.5f}, {float(resolved['longitude']):.5f})"
            return {
                "assistant": "customer",
                "intent": "order_confirming_extracted_address",
                "answer": (
                    f"J'ai extrait cette localisation depuis votre lien : {resolved['address']}{gps_part}. "
                    "Confirmez-vous cette adresse de livraison ? (oui / non)"
                ),
                "data": {
                    "session_id": session.id,
                    "state": "collecting_address",
                    "pending_location": draft["pending_location"],
                },
                "suggestions": ["Oui", "Non"],
            }
        return {
            "assistant": "customer",
            "intent": "order_collecting_address",
            "answer": (
                "Je n'ai pas pu lire les coordonnées de ce lien. "
                "Pouvez-vous préciser votre quartier et un repère proche, ou partager directement votre localisation WhatsApp ?"
            ),
            "data": {"session_id": session.id, "state": "collecting_address", "map_link_unresolved": True},
            "suggestions": ["Annuler"],
        }

    # 4. Position GPS WhatsApp [GPS:lat,lon] ou adresse texte classique
    lat, lon, cleaned_addr = _parse_gps_tag(raw_input)
    if lat is not None and lon is not None and cleaned_addr.startswith("Position GPS"):
        geocoded = location_service.reverse_geocode_nominatim(lat, lon)
        if geocoded:
            cleaned_addr = geocoded
    if len(cleaned_addr) < 3:
        return {
            "assistant": "customer",
            "intent": "order_collecting_address",
            "answer": "Veuillez indiquer une adresse de livraison plus précise (quartier, rue ou repère, ou partagez votre localisation WhatsApp).",
            "data": {"session_id": session.id, "state": "collecting_address"},
            "suggestions": ["Annuler"],
        }
    if lat is None and _is_address_too_vague(cleaned_addr):
        return {
            "assistant": "customer",
            "intent": "order_collecting_address",
            "answer": (
                f"Merci pour '{cleaned_addr}'. Pour faciliter la livraison, pouvez-vous préciser "
                "le quartier et un repère proche (ou partager votre localisation WhatsApp) ?"
            ),
            "data": {"session_id": session.id, "state": "collecting_address", "address_too_vague": True},
            "suggestions": ["Annuler"],
        }
    draft.pop("pending_location", None)
    zones = list(db.scalars(select(DeliveryZone).where(DeliveryZone.is_active.is_(True))).all())
    norm_addr = _normalize(f"{zone_hint} {cleaned_addr}")
    matched_zone = next((z for z in zones if _normalize(z.name) in norm_addr), None)
    if matched_zone is not None:
        draft["zone_id"] = matched_zone.id
        draft["zone_name"] = matched_zone.name
        draft["delivery_fee"] = str(matched_zone.fee)
    draft["address"] = cleaned_addr
    if lat is not None and lon is not None:
        draft["destination_latitude"] = lat
        draft["destination_longitude"] = lon
    return _advance_order_draft(db, session, draft, customer, channel)


def _is_explicit_cancel(norm_text: str) -> bool:
    """Détecte une demande d'annulation par mots entiers sans faux positifs (ex. 'Menontin')."""
    return bool(CANCEL_STRONG_RE.search(norm_text) or CANCEL_NO_RE.match(norm_text))


def _is_explicit_confirmation(norm_text: str) -> bool:
    """Détecte une confirmation par mots entiers sans faux positifs (ex. 'Dantokpa')."""
    return bool(CONFIRM_EXPLICIT_RE.search(norm_text))


def try_handle_customer_order_flow(
    db: Session,
    question: str,
    customer: Customer | None,
    channel: str = "web",
) -> dict[str, Any] | None:
    """Intercepte et fait avancer un parcours de commande conversationnelle client.

    Retourne un dictionnaire de réponse si le message relève d'une commande en
    cours ou d'une intention de commande, sinon None pour laisser le moteur
    d'information répondre.
    """
    norm = _normalize(question)
    active_session = (
        _get_active_customer_session(db, customer.id, channel)
        if customer is not None
        else None
    )

    # Annulation explicite d'une session en cours (sauf 'non' sur personnalisation, adresse proposée ou téléphone)
    is_contextual_no = (
        active_session is not None
        and active_session.state in ("collecting_customization", "collecting_address", "collecting_phone")
        and bool(CANCEL_NO_RE.match(norm))
    )
    if active_session is not None and _is_explicit_cancel(norm) and not is_contextual_no:
        active_session.state = "cancelled"
        db.commit()
        return {
            "assistant": "customer",
            "intent": "order_draft_cancelled",
            "answer": "Votre commande en cours a été annulée. N'hésitez pas si vous souhaitez commander autre chose.",
            "data": {"session_id": active_session.id, "state": "cancelled"},
            "suggestions": ["Quels sont vos produits disponibles ?", "Quelles sont les promotions actives ?"],
        }

    # Étape finale : confirmation explicite, modification de quantité ou création réelle
    if active_session is not None and active_session.state == "awaiting_confirmation" and customer is not None:
        draft = json.loads(active_session.draft_json)
        if _is_explicit_confirmation(norm):
            recipient_name = draft.get("recipient_name") or f"{customer.first_name} {customer.last_name}".strip()
            contact_phone = draft.get("contact_phone") or customer.phone
            if draft.get("recipient_name") and customer.last_name in ("", "-", "WhatsApp"):
                first, last = _split_full_name(draft["recipient_name"])
                customer.first_name = first
                customer.last_name = last

            delivery_input = None
            if draft["reception_mode"] == "livraison":
                delivery_addr = draft.get("address") or "Adresse à confirmer"
                delivery_input = DeliveryInput(
                    recipient_name=recipient_name,
                    recipient_phone=contact_phone,
                    address=delivery_addr,
                    zone_id=draft.get("zone_id"),
                    zone=draft.get("zone_name"),
                    destination_latitude=draft.get("destination_latitude"),
                    destination_longitude=draft.get("destination_longitude"),
                    fee=Decimal(str(draft.get("delivery_fee", "0.00"))),
                )
                _save_customer_address_if_new(db, customer.id, delivery_addr, draft.get("zone_name"))
            note_parts: list[str] = []
            if draft.get("recipient_name") or draft.get("contact_phone"):
                note_parts.append(f"Contact commande : {recipient_name} ({contact_phone})")
            if draft.get("custom_message"):
                note_parts.append(f"Message client : {draft['custom_message']}")
            special_notes = " | ".join(note_parts) if note_parts else None
            req_dt = (
                datetime.fromisoformat(str(draft["requested_datetime"]))
                if draft.get("requested_datetime")
                else None
            )
            order_channel_str = str(draft.get("order_channel_override") or channel)
            created_by_uid = draft.get("created_by_user_id")
            payload = OrderCreate(
                channel=OrderChannel(order_channel_str),
                reception_mode=ReceptionMode(draft["reception_mode"]),
                requested_datetime=req_dt,
                requested_slot=draft.get("requested_slot"),
                special_instructions=special_notes,
                promotion_code=draft.get("promotion_code"),
                items=[
                    OrderItemCreate(
                        product_id=item.get("product_id"),
                        custom_product_name=item["product_name"] if item.get("product_id") is None else None,
                        custom_specifications=item.get("custom_specifications") if item.get("product_id") is None else None,
                        quantity=item["quantity"],
                        option_ids=list(item.get("option_ids") or []),
                        custom_message=draft.get("custom_message"),
                        reference_image_url=item.get("reference_image_url"),
                    )
                    for item in draft["items"]
                ],
                delivery=delivery_input,
            )
            try:
                order = order_service.create_order(
                    db=db,
                    payload=payload,
                    customer_id=customer.id,
                    created_by_user_id=int(created_by_uid) if created_by_uid is not None else None,
                )
            except HTTPException as exc:
                return {
                    "assistant": "customer",
                    "intent": "order_creation_error",
                    "answer": f"Impossible de valider la commande pour le moment : {exc.detail}.",
                    "data": {"session_id": active_session.id, "state": "awaiting_confirmation", "error": str(exc.detail)},
                    "suggestions": ["Annuler"],
                }
            from app.modules.assistants_whatsapp import customer_memory_service

            customer_memory_service.record_ordered_products_in_memory(
                db,
                customer=customer,
                product_names=[str(it["product_name"]) for it in draft["items"]],
            )
            if created_by_uid is not None:
                db.add(
                    AuditLog(
                        user_id=int(created_by_uid),
                        action="staff_whatsapp_order_created",
                        entity_type="order",
                        entity_id=str(order.id),
                    )
                )
            active_session.state = "completed"
            db.commit()

            pin_part = (
                f" Code PIN de livraison : {order.delivery.delivery_pin}."
                if order.delivery and order.delivery.delivery_pin
                else ""
            )
            if draft.get("has_custom_quote_items"):
                from app.modules.assistants_whatsapp import escalation_service

                ref_urls = [
                    str(it["reference_image_url"])
                    for it in draft.get("items", [])
                    if it.get("reference_image_url")
                ]
                photo_part = f" Photo modèle : {ref_urls[0]}" if ref_urls else ""
                escalation_service._notify_escalation_recipients(
                    db,
                    customer=customer,
                    title=f"Devis sur mesure requis ({order.reference})",
                    alert_text=(
                        f"Nouvelle commande sur mesure {order.reference} à chiffrer. "
                        f"Client : {recipient_name} ({contact_phone}). "
                        f"Articles : {draft.get('summary') or 'Sur mesure'}.{photo_part}"
                    ),
                )
                created_answer = (
                    f"Votre commande sur mesure {order.reference} est enregistrée ! "
                    f"Un membre de l'atelier a été notifié et va confirmer le tarif définitif avec vous rapidement.{pin_part}"
                )
                post_suggestions = ["Où en sont mes commandes ?", "Quels sont vos horaires ?"]
            else:
                created_answer = (
                    f"Votre commande {order.reference} est enregistrée pour un total de "
                    f"{float(order.total_amount):.0f} FCFA.{pin_part} "
                    "Vous pouvez régler par Mobile Money en répondant 'Payer ma commande' ou en espèces à la remise."
                )
                post_suggestions = ["Payer ma commande", "Où en sont mes commandes ?"]
            return {
                "assistant": "customer",
                "intent": "order_created",
                "answer": created_answer,
                "data": {
                    "order_id": order.id,
                    "reference": order.reference,
                    "channel": order.channel.value,
                    "total_amount": float(order.total_amount),
                    "has_custom_quote_items": bool(draft.get("has_custom_quote_items")),
                    "delivery_pin": order.delivery.delivery_pin if order.delivery else None,
                },
                "suggestions": post_suggestions,
            }

        # Application d'un code promotionnel avant confirmation
        promo_match = PROMO_CODE_RE.search(question)
        if promo_match:
            draft["promotion_code"] = promo_match.group(1).upper()
            active_session.draft_json = json.dumps(draft)
            db.commit()
            return _build_confirmation_reply(active_session, draft)

        # Ajout d'un message personnalisé sur gâteau / commande
        if norm.startswith("message") and ":" in question:
            custom_msg = question.split(":", 1)[1].strip()[:250]
            if custom_msg:
                draft["custom_message"] = custom_msg
                active_session.draft_json = json.dumps(draft)
                db.commit()
                return _build_confirmation_reply(active_session, draft)

        # Ajout d'un produit supplémentaire dans le panier multi-produits
        if any(w in norm for w in ("ajouter", "ajoute", "plus ", "rajoute")):
            added_prod = _find_matching_product(db, norm)
            if added_prod is not None:
                added_qty = _extract_quantity(norm) or 1
                existing = next((it for it in draft["items"] if it["product_id"] == added_prod.id), None)
                if existing is not None:
                    existing["quantity"] += added_qty
                else:
                    draft["items"].append(
                        {"product_id": added_prod.id, "product_name": added_prod.name, "quantity": added_qty}
                    )
                _recompute_draft_cart(db, draft)
                active_session.draft_json = json.dumps(draft)
                db.commit()
                return _build_confirmation_reply(active_session, draft)

        # Retrait d'un produit du panier multi-produits
        if any(w in norm for w in ("retirer", "retire", "supprimer", "enlever")):
            removed_prod = _find_matching_product(db, norm)
            if removed_prod is not None and len(draft["items"]) > 1:
                draft["items"] = [it for it in draft["items"] if it["product_id"] != removed_prod.id]
                _recompute_draft_cart(db, draft)
                active_session.draft_json = json.dumps(draft)
                db.commit()
                return _build_confirmation_reply(active_session, draft)

        # Permettre la correction de quantité ou de produit avant confirmation (sans confondre une heure '16h' avec une quantité)
        new_product = _find_matching_product(db, norm)
        has_time_only = bool(TIME_HINT_RE.search(norm)) and new_product is None
        new_qty = None if has_time_only else _extract_quantity(norm)
        if new_qty is not None or new_product is not None:
            current_item = draft["items"][0]
            target_product = new_product or (
                db.get(Product, current_item["product_id"]) if current_item.get("product_id") is not None else None
            )
            if target_product is not None:
                updated_qty = new_qty if new_qty is not None else current_item["quantity"]
                existing = next((it for it in draft["items"] if it["product_id"] == target_product.id), None)
                if existing is not None:
                    existing["quantity"] = updated_qty
                else:
                    draft["items"][0] = {
                        "product_id": target_product.id,
                        "product_name": target_product.name,
                        "quantity": updated_qty,
                    }
                _recompute_draft_cart(db, draft)
                active_session.draft_json = json.dumps(draft)
                db.commit()
                return _build_confirmation_reply(active_session, draft)

        return {
            "assistant": "customer",
            "intent": "order_awaiting_confirmation",
            "answer": "Répondez 'oui' pour confirmer, 'non' pour annuler, ou indiquez une nouvelle quantité (ex. '2 Tarte Citron').",
            "data": {"session_id": active_session.id, "state": "awaiting_confirmation"},
            "suggestions": ["Oui, je confirme", "Non, annuler"],
        }

    # Étape 1b : collecte des options de personnalisation (uniquement si le panier contient des produits personnalisables)
    if active_session is not None and active_session.state == "collecting_customization" and customer is not None:
        if _is_side_info_question(norm):
            return None
        draft = json.loads(active_session.draft_json)
        customizable = _get_draft_customizable_options(db, draft)
        matched_any = False
        for entry in customizable:
            item_ref = next((it for it in draft["items"] if it.get("product_id") == entry["product_id"]), None)
            if item_ref is None:
                continue
            selected_ids: list[int] = list(item_ref.get("option_ids") or [])
            for opt in entry["options"]:
                opt_norm = _normalize(opt.name)
                if opt_norm in norm or any(w in norm for w in opt_norm.split() if len(w) >= 4):
                    if opt.id not in selected_ids:
                        selected_ids.append(opt.id)
                        matched_any = True
            item_ref["option_ids"] = selected_ids

        if "message" in norm and ":" in question:
            custom_msg = question.split(":", 1)[1].strip()[:250]
            if custom_msg:
                draft["custom_message"] = custom_msg
                matched_any = True

        if not matched_any and any(w in norm for w in ("non", "aucun", "standard", "rien", "pas besoin")):
            draft["customization_done"] = True
            return _advance_order_draft(db, active_session, draft, customer, channel)

        if not matched_any:
            return {
                "assistant": "customer",
                "intent": "order_collecting_customization",
                "answer": "Je n'ai pas reconnu cette option. Indiquez le nom exact d'une option proposée ou répondez 'non merci' pour la version standard.",
                "data": {"session_id": active_session.id, "state": "collecting_customization"},
                "suggestions": ["Non merci", "Annuler"],
            }

        draft["customization_done"] = True
        _recompute_draft_cart(db, draft)
        return _advance_order_draft(db, active_session, draft, customer, channel)

    # Étape 2a : collecte de la date et heure souhaitées
    if active_session is not None and active_session.state == "collecting_date" and customer is not None:
        if _is_side_info_question(norm):
            return None
        draft = json.loads(active_session.draft_json)
        req_dt, req_slot, err_msg = parse_requested_date_text(db, question, draft, channel=channel)
        if err_msg or req_dt is None:
            return {
                "assistant": "customer",
                "intent": "order_collecting_date",
                "answer": err_msg or "Pour quelle date et quelle heure souhaitez-vous votre commande ?",
                "data": {"session_id": active_session.id, "state": "collecting_date"},
                "suggestions": ["Demain 14h", "Annuler"],
            }
        draft["requested_datetime"] = req_dt.isoformat()
        draft["requested_slot"] = req_slot
        return _advance_order_draft(db, active_session, draft, customer, channel)

    # Étape 2b : collecte de l'adresse de livraison (avec lien Maps + confirmation, GPS, précision et adresse enregistrée)
    if active_session is not None and active_session.state == "collecting_address" and customer is not None:
        if _is_side_info_question(norm):
            return None
        draft = json.loads(active_session.draft_json)
        return _process_address_step(
            db=db,
            session=active_session,
            draft=draft,
            customer=customer,
            channel=channel,
            raw_input=question,
        )

    # Étape 2c : collecte du nom et prénom du client
    if active_session is not None and active_session.state == "collecting_customer_name" and customer is not None:
        if _is_side_info_question(norm):
            return None
        raw_name = _clean_customer_name(question)
        if len(raw_name) < 2 or len(raw_name.split()) < 2:
            return {
                "assistant": "customer",
                "intent": "order_collecting_customer_name",
                "answer": "Veuillez indiquer votre prénom et votre nom complet (ex. Amina Diallo).",
                "data": {"session_id": active_session.id, "state": "collecting_customer_name"},
                "suggestions": ["Annuler"],
            }
        draft = json.loads(active_session.draft_json)
        draft["recipient_name"] = raw_name
        if (customer.last_name or "").strip().lower() in ("", "whatsapp", "atelier", "test"):
            first, last = _split_full_name(raw_name)
            customer.first_name = first
            customer.last_name = last
        return _advance_order_draft(db, active_session, draft, customer, channel)

    # Étape 2d : collecte du numéro d'appel
    if active_session is not None and active_session.state == "collecting_phone" and customer is not None:
        if _is_side_info_question(norm):
            return None
        draft = json.loads(active_session.draft_json)
        if any(w in norm for w in ("meme", "oui", "pareil", "celui", "whatsapp", "identique")):
            draft["contact_phone"] = customer.phone
            return _advance_order_draft(db, active_session, draft, customer, channel)

        phone_match = PHONE_RE.search(question)
        if not phone_match:
            return {
                "assistant": "customer",
                "intent": "order_collecting_phone",
                "answer": (
                    f"Numéro invalide. Veuillez saisir un numéro d'appel valide "
                    f"ou répondre 'même' pour utiliser {customer.phone}."
                ),
                "data": {"session_id": active_session.id, "state": "collecting_phone"},
                "suggestions": ["Même numéro", "Annuler"],
            }
        draft["contact_phone"] = normalize_phone(phone_match.group(0))
        return _advance_order_draft(db, active_session, draft, customer, channel)

    # Étape 2 : collecte du mode de réception (retrait ou livraison + zone)
    if active_session is not None and active_session.state == "collecting_delivery" and customer is not None:
        if _is_side_info_question(norm):
            return None
        draft = json.loads(active_session.draft_json)

        if "retrait" in norm or "atelier" in norm:
            draft["reception_mode"] = "retrait"
            draft["delivery_fee"] = "0.00"
            return _advance_order_draft(db, active_session, draft, customer, channel)

        if "livraison" in norm or "livrer" in norm:
            zones = list(db.scalars(select(DeliveryZone).where(DeliveryZone.is_active.is_(True))).all())
            matched_zone = next((z for z in zones if _normalize(z.name) in norm), None)
            fee = matched_zone.fee if matched_zone else Decimal("0.00")

            draft["reception_mode"] = "livraison"
            draft["zone_id"] = matched_zone.id if matched_zone else None
            draft["zone_name"] = matched_zone.name if matched_zone else None
            draft["delivery_fee"] = str(fee)
            if _has_explicit_address(norm):
                draft["address"] = question.strip()
            else:
                draft["address"] = None

            return _advance_order_draft(db, active_session, draft, customer, channel)

        # Correction du panier en cours de collecte (ex. "J'ai dit deux Tartes Citron et 1 gâteau")
        corrected_items = extract_order_items_from_text(db, norm)
        if corrected_items:
            draft["items"] = corrected_items
            _recompute_draft_cart(db, draft)
            active_session.draft_json = json.dumps(draft)
            db.commit()
            return {
                "assistant": "customer",
                "intent": "order_collecting_delivery",
                "answer": (
                    f"C'est corrigé : {draft['summary']} ({float(Decimal(draft['subtotal'])):.0f} FCFA). "
                    "Souhaitez-vous un retrait à l'atelier ou une livraison ?"
                ),
                "data": {
                    "session_id": active_session.id,
                    "state": "collecting_delivery",
                    "subtotal": float(Decimal(draft["subtotal"])),
                    "items": draft["items"],
                },
                "suggestions": ["Retrait à l'atelier", "Livraison", "Annuler"],
            }

        return {
            "assistant": "customer",
            "intent": "order_collecting_delivery",
            "answer": "Souhaitez-vous un retrait à l'atelier ou une livraison (précisez votre zone) ?",
            "data": {"session_id": active_session.id, "state": "collecting_delivery"},
            "suggestions": ["Retrait à l'atelier", "Livraison"],
        }

    # Étape 1 : détection d'une nouvelle intention de commande (hors demandes d'escalade, paiement, avis ou annulation)
    non_order_markers = ("humain", "conseiller", "service client", "reclamation", "parler a", "payer", "avis", "parrainage", "annuler ma commande")
    if any(m in norm for m in non_order_markers):
        return None

    extracted_items = extract_order_items_from_text(db, norm)
    has_direct_qty_and_product = bool(
        extracted_items
        and _extract_quantity(norm) is not None
        and not _is_side_info_question(norm)
        and "?" not in question
    )
    order_verbs = ("commander", "je veux", "je voudrais", "achete", "prendre", "passe une commande", "passer commande")
    if not any(v in norm for v in order_verbs) and not has_direct_qty_and_product:
        return None

    # Si le message est une question promo/info avec "je veux" (ex. "Je veux promo"), laisser le moteur info répondre
    if _is_side_info_question(norm) and not extracted_items:
        return None

    if customer is None:
        return {
            "assistant": "customer",
            "intent": "order_auth_required",
            "answer": "Pour passer une commande par discussion, veuillez d'abord vous connecter à votre compte client.",
            "data": {"requires_login": True},
            "suggestions": ["Quels sont vos produits disponibles ?"],
        }

    if not extracted_items:
        return {
            "assistant": "customer",
            "intent": "order_product_not_found",
            "answer": "Je n'ai pas identifié le produit souhaité. Indiquez le nom exact du produit et la quantité désirée.",
            "data": {},
            "suggestions": ["Quels sont vos produits disponibles ?"],
        }

    draft: dict[str, Any] = {"items": extracted_items}
    _recompute_draft_cart(db, draft)

    session = AssistantSession(
        customer_id=customer.id,
        channel=channel,
        state="collecting_delivery",
        draft_json=json.dumps(draft),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return _advance_order_draft(db, session, draft, customer, channel)


def _apply_extra_draft_fields(
    db: Session,
    draft: dict[str, Any],
    payload: dict[str, Any],
    customer: Customer,
) -> None:
    """Applique tous les champs complémentaires fournis dans un même message client (one-shot)."""
    mode = _normalize(str(payload.get("reception_mode") or ""))
    raw_addr = str(payload.get("address") or "").strip()
    zone_hint_raw = str(payload.get("zone_name") or "").strip()

    if "retrait" in mode or "atelier" in mode:
        draft["reception_mode"] = "retrait"
        draft["delivery_fee"] = "0.00"
        draft.pop("address", None)
        draft.pop("zone_id", None)
        draft.pop("zone_name", None)
        draft.pop("destination_latitude", None)
        draft.pop("destination_longitude", None)
    elif "livraison" in mode or "livrer" in mode or (len(raw_addr) >= 3 and not draft.get("reception_mode")):
        draft["reception_mode"] = "livraison"

    if draft.get("reception_mode") == "livraison":
        if len(raw_addr) >= 3 and not _is_address_too_vague(raw_addr):
            map_url = location_service.extract_allowed_map_url(raw_addr)
            if map_url is not None:
                resolved = location_service.resolve_map_link(raw_addr)
                if resolved and resolved.get("resolved") and resolved.get("address"):
                    draft["address"] = str(resolved["address"])[:250]
                    if resolved.get("latitude") is not None and resolved.get("longitude") is not None:
                        draft["destination_latitude"] = float(resolved["latitude"])
                        draft["destination_longitude"] = float(resolved["longitude"])
            else:
                draft["address"] = raw_addr[:250]

        zone_search = _normalize(f"{zone_hint_raw} {draft.get('address') or raw_addr}")
        if zone_search:
            zones = list(db.scalars(select(DeliveryZone).where(DeliveryZone.is_active.is_(True))).all())
            matched_zone = next((z for z in zones if _normalize(z.name) in zone_search), None)
            if matched_zone is not None:
                draft["zone_id"] = matched_zone.id
                draft["zone_name"] = matched_zone.name
                draft["delivery_fee"] = str(matched_zone.fee)
            elif "delivery_fee" not in draft:
                draft["delivery_fee"] = "0.00"

    raw_date = str(payload.get("requested_date") or "").strip()
    raw_slot = str(payload.get("requested_slot") or "").strip()
    date_input = f"{raw_date} {raw_slot}".strip()
    if date_input:
        parsed_dt, display_dt, err_msg = parse_requested_date_text(db, date_input, draft)
        if parsed_dt is not None and not err_msg:
            draft["requested_datetime"] = parsed_dt.isoformat()
            draft["requested_slot"] = (raw_slot or display_dt or "")[:80] or None

    raw_name = str(payload.get("customer_name") or "").strip()
    if len(raw_name.split()) >= 2:
        draft["recipient_name"] = raw_name[:120]

    if bool(payload.get("use_same_phone")):
        draft["contact_phone"] = customer.phone
    else:
        raw_phone = str(payload.get("phone") or "").strip()
        if raw_phone:
            m_phone = PHONE_RE.search(raw_phone)
            if m_phone:
                draft["contact_phone"] = normalize_phone(m_phone.group(0))

    raw_promo = str(payload.get("promo_code") or "").strip().upper()
    if raw_promo and len(raw_promo) >= 3:
        draft["promotion_code"] = raw_promo[:50]

    raw_custom_msg = str(payload.get("custom_message") or "").strip()
    if raw_custom_msg:
        draft["custom_message"] = raw_custom_msg[:250]

    if bool(payload.get("skip_customization")):
        draft["customization_done"] = True
    else:
        opt_names = payload.get("option_names") or []
        if isinstance(opt_names, list) and opt_names:
            customizable = _get_draft_customizable_options(db, draft)
            norm_requested = [_normalize(str(n)) for n in opt_names if str(n).strip()]
            for entry in customizable:
                item_ref = next((it for it in draft["items"] if it.get("product_id") == entry["product_id"]), None)
                if item_ref is None:
                    continue
                selected_ids = list(item_ref.get("option_ids") or [])
                for opt in entry["options"]:
                    opt_norm = _normalize(opt.name)
                    if any(req in opt_norm or opt_norm in req for req in norm_requested):
                        if opt.id not in selected_ids:
                            selected_ids.append(opt.id)
                item_ref["option_ids"] = selected_ids
            if any(it.get("option_ids") for it in draft["items"]):
                draft["customization_done"] = True
            _recompute_draft_cart(db, draft)


def record_customer_reference_image(db: Session, customer_id: int, image_url: str) -> None:
    """Mémorise temporairement (2 h) l'URL d'une photo modèle envoyée par un client sur WhatsApp."""
    now = datetime.now(timezone.utc)
    sess = db.scalar(
        select(AssistantSession)
        .where(
            AssistantSession.customer_id == customer_id,
            AssistantSession.channel == "whatsapp_media_ref",
            AssistantSession.state == "reference_image",
        )
        .order_by(AssistantSession.id.desc())
    )
    if sess is None:
        sess = AssistantSession(
            customer_id=customer_id,
            channel="whatsapp_media_ref",
            state="reference_image",
            draft_json=json.dumps({"reference_image_url": image_url[:500]}),
            expires_at=now + timedelta(hours=2),
        )
        db.add(sess)
    else:
        sess.draft_json = json.dumps({"reference_image_url": image_url[:500]})
        sess.expires_at = now + timedelta(hours=2)
    db.commit()


def consume_customer_reference_image(db: Session, customer_id: int) -> str | None:
    """Récupère et consomme l'URL de la dernière photo modèle envoyée par le client (si non expirée)."""
    now = datetime.now(timezone.utc)
    sess = db.scalar(
        select(AssistantSession)
        .where(
            AssistantSession.customer_id == customer_id,
            AssistantSession.channel == "whatsapp_media_ref",
            AssistantSession.state == "reference_image",
        )
        .order_by(AssistantSession.id.desc())
    )
    if sess is None:
        return None
    if _ensure_aware(sess.expires_at) < now:
        sess.state = "expired"
        db.commit()
        return None
    try:
        url = str(json.loads(sess.draft_json).get("reference_image_url") or "").strip() or None
    except Exception:
        url = None
    sess.state = "consumed"
    db.commit()
    return url


def apply_structured_order_action(
    db: Session,
    *,
    action: str,
    payload: dict[str, Any],
    customer: Customer,
    channel: str = "whatsapp",
) -> dict[str, Any] | None:
    """Exécute une action de commande structurée émise par le LLM sur la session client réelle."""
    active_session = _get_active_customer_session(db, customer.id, channel)

    if action == "cancel_order":
        if active_session is None:
            return {
                "assistant": "customer",
                "intent": "order_draft_cancelled",
                "answer": "Vous n'avez aucune commande en cours de préparation. Dites-moi ce qui vous ferait plaisir.",
                "data": {"state": "idle"},
                "suggestions": ["Quels sont vos produits disponibles ?"],
            }
        active_session.state = "cancelled"
        db.commit()
        return {
            "assistant": "customer",
            "intent": "order_draft_cancelled",
            "answer": "Votre commande en cours a été annulée. N'hésitez pas si vous souhaitez commander autre chose.",
            "data": {"session_id": active_session.id, "state": "cancelled"},
            "suggestions": ["Quels sont vos produits disponibles ?", "Quelles sont les promotions actives ?"],
        }

    if action == "start_custom_order":
        custom_name = str(payload.get("custom_product_name") or "").strip()[:160]
        custom_specs = str(payload.get("custom_specifications") or "").strip()[:800]
        if not custom_name:
            return None
        try:
            qty = max(1, int(payload.get("quantity") or 1))
        except (TypeError, ValueError):
            qty = 1
        ref_img_url = str(payload.get("reference_image_url") or "").strip()[:500] or consume_customer_reference_image(
            db, customer.id
        )
        custom_item = {
            "product_id": None,
            "product_name": custom_name,
            "quantity": qty,
            "is_custom": True,
            "custom_specifications": custom_specs or "Création sur mesure (prix sur devis)",
            "reference_image_url": ref_img_url,
        }
        if active_session is None:
            draft: dict[str, Any] = {
                "items": [custom_item],
                "customization_done": True,
            }
            _recompute_draft_cart(db, draft)
            _apply_extra_draft_fields(db, draft, payload, customer)
            session = AssistantSession(
                customer_id=customer.id,
                channel=channel,
                state="collecting_delivery",
                draft_json=json.dumps(draft),
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
            )
            db.add(session)
            db.commit()
            db.refresh(session)
            return _advance_order_draft(db, session, draft, customer, channel)

        draft = json.loads(active_session.draft_json)
        draft["items"].append(custom_item)
        draft["customization_done"] = True
        _recompute_draft_cart(db, draft)
        _apply_extra_draft_fields(db, draft, payload, customer)
        active_session.draft_json = json.dumps(draft)
        db.commit()
        return _advance_order_draft(db, active_session, draft, customer, channel)

    if action in ("set_cart", "add_to_cart", "remove_from_cart", "upsert_order"):
        raw_items = payload.get("items") or []
        resolved_items: list[dict[str, Any]] = []
        if isinstance(raw_items, list):
            for entry in raw_items:
                if not isinstance(entry, dict):
                    continue
                prod_name = str(entry.get("product_name") or entry.get("product") or "").strip()
                if not prod_name:
                    continue
                prod = _find_matching_product(db, _normalize(prod_name))
                if prod is None:
                    continue
                try:
                    qty = max(1, int(entry.get("quantity") or entry.get("qty") or 1))
                except (TypeError, ValueError):
                    qty = 1
                existing = next((it for it in resolved_items if it["product_id"] == prod.id), None)
                if existing is not None:
                    existing["quantity"] += qty
                else:
                    resolved_items.append(
                        {"product_id": prod.id, "product_name": prod.name, "quantity": qty}
                    )

        if not resolved_items:
            if action == "upsert_order" and active_session is not None:
                draft = json.loads(active_session.draft_json)
                _apply_extra_draft_fields(db, draft, payload, customer)
                active_session.draft_json = json.dumps(draft)
                db.commit()
                return _advance_order_draft(db, active_session, draft, customer, channel)
            return None

        if active_session is None:
            draft: dict[str, Any] = {"items": resolved_items}
            _recompute_draft_cart(db, draft)
            _apply_extra_draft_fields(db, draft, payload, customer)
            session = AssistantSession(
                customer_id=customer.id,
                channel=channel,
                state="collecting_delivery",
                draft_json=json.dumps(draft),
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
            )
            db.add(session)
            db.commit()
            db.refresh(session)
            return _advance_order_draft(db, session, draft, customer, channel)

        draft = json.loads(active_session.draft_json)
        if action in ("set_cart", "upsert_order"):
            draft["items"] = resolved_items
        elif action == "add_to_cart":
            for item in resolved_items:
                existing = next((it for it in draft["items"] if it.get("product_id") == item["product_id"]), None)
                if existing is not None:
                    existing["quantity"] += item["quantity"]
                else:
                    draft["items"].append(item)
        elif action == "remove_from_cart":
            remove_ids = {it["product_id"] for it in resolved_items}
            remaining = [it for it in draft["items"] if it.get("product_id") not in remove_ids]
            if remaining:
                draft["items"] = remaining

        _recompute_draft_cart(db, draft)
        _apply_extra_draft_fields(db, draft, payload, customer)
        active_session.draft_json = json.dumps(draft)
        db.commit()
        return _advance_order_draft(db, active_session, draft, customer, channel)

    if active_session is None:
        return None

    draft = json.loads(active_session.draft_json)

    if action == "set_delivery":
        mode = _normalize(str(payload.get("reception_mode") or ""))
        if "retrait" in mode or "atelier" in mode:
            draft["reception_mode"] = "retrait"
            draft["delivery_fee"] = "0.00"
            return _advance_order_draft(db, active_session, draft, customer, channel)
        if "livraison" in mode or "livrer" in mode:
            zones = list(db.scalars(select(DeliveryZone).where(DeliveryZone.is_active.is_(True))).all())
            zone_hint = _normalize(f"{payload.get('zone_name') or ''} {payload.get('address') or ''}")
            matched_zone = next((z for z in zones if _normalize(z.name) in zone_hint), None)
            fee = matched_zone.fee if matched_zone else Decimal("0.00")
            draft["reception_mode"] = "livraison"
            draft["zone_id"] = matched_zone.id if matched_zone else None
            draft["zone_name"] = matched_zone.name if matched_zone else None
            draft["delivery_fee"] = str(fee)
            raw_addr = str(payload.get("address") or "").strip()
            if len(raw_addr) >= 3:
                draft["address"] = raw_addr
            return _advance_order_draft(db, active_session, draft, customer, channel)
        return None

    if action == "set_customization":
        skip = bool(payload.get("skip_customization"))
        if skip:
            draft["customization_done"] = True
            return _advance_order_draft(db, active_session, draft, customer, channel)
        opt_names = payload.get("option_names") or []
        customizable = _get_draft_customizable_options(db, draft)
        if isinstance(opt_names, list) and opt_names:
            norm_requested = [_normalize(str(n)) for n in opt_names if str(n).strip()]
            for entry in customizable:
                item_ref = next((it for it in draft["items"] if it["product_id"] == entry["product_id"]), None)
                if item_ref is None:
                    continue
                selected_ids = list(item_ref.get("option_ids") or [])
                for opt in entry["options"]:
                    opt_norm = _normalize(opt.name)
                    if any(req in opt_norm or opt_norm in req for req in norm_requested):
                        if opt.id not in selected_ids:
                            selected_ids.append(opt.id)
                item_ref["option_ids"] = selected_ids
        custom_msg = str(payload.get("custom_message") or "").strip()[:250]
        if custom_msg:
            draft["custom_message"] = custom_msg
        draft["customization_done"] = True
        _recompute_draft_cart(db, draft)
        return _advance_order_draft(db, active_session, draft, customer, channel)

    if action == "set_requested_date":
        raw_date = str(payload.get("requested_date") or "").strip()
        raw_slot = str(payload.get("requested_slot") or "").strip()
        combined_date = f"{raw_date} {raw_slot}".strip()
        if not combined_date:
            return None
        req_dt, req_slot, err_msg = parse_requested_date_text(db, combined_date, draft, channel=channel)
        if err_msg or req_dt is None:
            return {
                "assistant": "customer",
                "intent": "order_collecting_date",
                "answer": err_msg or "Pour quelle date et quelle heure souhaitez-vous votre commande ?",
                "data": {"session_id": active_session.id, "state": "collecting_date"},
                "suggestions": ["Demain 14h", "Annuler"],
            }
        draft["requested_datetime"] = req_dt.isoformat()
        draft["requested_slot"] = raw_slot or req_slot
        return _advance_order_draft(db, active_session, draft, customer, channel)

    if action == "set_address":
        raw_addr = str(payload.get("address") or "").strip()
        if not raw_addr:
            return None
        return _process_address_step(
            db=db,
            session=active_session,
            draft=draft,
            customer=customer,
            channel=channel,
            raw_input=raw_addr,
            zone_hint=str(payload.get("zone_name") or ""),
        )

    if action == "set_customer_name":
        raw_name = _clean_customer_name(str(payload.get("customer_name") or ""))
        if len(raw_name) < 2 or len(raw_name.split()) < 2:
            return {
                "assistant": "customer",
                "intent": "order_collecting_customer_name",
                "answer": "Pouvez-vous m'indiquer votre prénom et votre nom complet pour enregistrer la commande ?",
                "data": {"session_id": active_session.id, "state": "collecting_customer_name"},
                "suggestions": ["Annuler"],
            }
        draft["recipient_name"] = raw_name
        if (customer.last_name or "").strip().lower() in ("", "whatsapp", "atelier", "test"):
            first, last = _split_full_name(raw_name)
            customer.first_name = first
            customer.last_name = last
        return _advance_order_draft(db, active_session, draft, customer, channel)

    if action == "set_phone":
        use_same = bool(payload.get("use_same_phone"))
        if use_same:
            draft["contact_phone"] = customer.phone
            return _advance_order_draft(db, active_session, draft, customer, channel)
        raw_phone = str(payload.get("phone") or "").strip()
        phone_match = PHONE_RE.search(raw_phone)
        if not phone_match:
            return {
                "assistant": "customer",
                "intent": "order_collecting_phone",
                "answer": (
                    f"Ce numéro ne semble pas valide. Indiquez votre numéro d'appel "
                    f"ou répondez 'même' pour utiliser {customer.phone}."
                ),
                "data": {"session_id": active_session.id, "state": "collecting_phone"},
                "suggestions": ["Même numéro", "Annuler"],
            }
        draft["contact_phone"] = normalize_phone(phone_match.group(0))
        return _advance_order_draft(db, active_session, draft, customer, channel)

    if action == "apply_promo":
        code = str(payload.get("promo_code") or "").strip().upper()
        if not code:
            return None
        draft["promotion_code"] = code
        active_session.draft_json = json.dumps(draft)
        db.commit()
        return _advance_order_draft(db, active_session, draft, customer, channel)

    if action == "set_custom_message":
        custom_msg = str(payload.get("custom_message") or "").strip()[:250]
        if not custom_msg:
            return None
        draft["custom_message"] = custom_msg
        active_session.draft_json = json.dumps(draft)
        db.commit()
        return _advance_order_draft(db, active_session, draft, customer, channel)

    if action == "confirm_order":
        if active_session.state == "awaiting_confirmation":
            return try_handle_customer_order_flow(db=db, question="oui", customer=customer, channel=channel)
        return _advance_order_draft(db, active_session, draft, customer, channel)

    return None


def _staff_has_role(staff: User, *allowed: str) -> bool:
    """Vérifie si l'utilisateur personnel possède admin ou l'un des rôles demandés."""
    roles = staff.role_codes
    return "admin" in roles or bool(roles & set(allowed))


def try_propose_staff_action(
    db: Session,
    question: str,
    staff: User,
) -> dict[str, Any] | None:
    """Détecte une demande d'écriture du personnel et crée une action en attente de confirmation."""
    norm = _normalize(question)

    # 1. Changement de statut de commande (ex. "Passe la commande CMD-... en prete")
    ref_match = ORDER_REF_RE.search(question)
    if ref_match and any(w in norm for w in ("passe", "statut", "met", "change", "confirme", "annule")):
        if not _staff_has_role(staff, "commercial", "production"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas de modifier le statut d'une commande.",
                "data": {"authorized": False},
                "suggestions": [],
            }
        order_ref = ref_match.group(0).upper()
        order = db.scalar(select(Order).where(Order.reference == order_ref))
        if order is None:
            return {
                "assistant": "staff",
                "intent": "action_target_not_found",
                "answer": f"Commande {order_ref} introuvable.",
                "data": {},
                "suggestions": [],
            }

        status_map = {
            "confirmee": OrderStatus.CONFIRMED,
            "attente": OrderStatus.PENDING_PRODUCTION,
            "preparation": OrderStatus.IN_PREPARATION,
            "prete": OrderStatus.READY,
            "livraison": OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP,
            "livree": OrderStatus.DELIVERED_OR_PICKED_UP,
            "retiree": OrderStatus.DELIVERED_OR_PICKED_UP,
            "terminee": OrderStatus.COMPLETED,
            "annulee": OrderStatus.CANCELLED,
            "refusee": OrderStatus.REFUSED,
        }
        target_status = next((st for kw, st in status_map.items() if kw in norm), None)
        if target_status is None:
            return {
                "assistant": "staff",
                "intent": "action_clarification_needed",
                "answer": "Précisez le nouveau statut souhaité (confirmee, en_preparation, prete, terminee, annulee).",
                "data": {},
                "suggestions": [],
            }

        summary = f"Passer la commande {order.reference} de '{order.status.value}' vers '{target_status.value}'"
        action = AssistantPendingAction(
            user_id=staff.id,
            action_type="update_order_status",
            summary=summary,
            payload_json=json.dumps({"order_id": order.id, "new_status": target_status.value}),
            status=PendingActionStatus.PENDING,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
        db.add(action)
        db.commit()
        db.refresh(action)
        return {
            "assistant": "staff",
            "intent": "action_proposed",
            "answer": f"Action proposée : {summary}. Confirmez-la pour l'exécuter.",
            "data": {"action_id": action.id, "action_type": action.action_type, "summary": summary, "requires_confirmation": True},
            "suggestions": [],
        }

    # 2. Mouvement de stock (ex. "Ajoute 10 kg de farine en stock" / "Retire 2 kg de beurre du stock")
    if "stock" in norm and any(w in norm for w in ("ajoute", "entree", "retire", "sortie", "perte")):
        if not _staff_has_role(staff, "stocks_finances", "production"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas d'enregistrer un mouvement de stock.",
                "data": {"authorized": False},
                "suggestions": [],
            }
        qty_match = NUMBER_RE.search(norm)
        ingredients = list(db.scalars(select(Ingredient)).all())
        matched_ing = next((i for i in ingredients if _normalize(i.name) in norm), None)
        if matched_ing is None or qty_match is None:
            return {
                "assistant": "staff",
                "intent": "action_clarification_needed",
                "answer": "Précisez l'ingrédient exact et la quantité pour le mouvement de stock.",
                "data": {},
                "suggestions": [],
            }

        qty_str = qty_match.group(1).replace(",", ".")
        if "perte" in norm:
            mv_type = StockMovementType.WASTE
        elif "retire" in norm or "sortie" in norm:
            mv_type = StockMovementType.OUT
        else:
            mv_type = StockMovementType.IN

        summary = f"Mouvement de stock ({mv_type.value}) : {qty_str} {matched_ing.unit} de {matched_ing.name}"
        action = AssistantPendingAction(
            user_id=staff.id,
            action_type="stock_movement",
            summary=summary,
            payload_json=json.dumps(
                {"ingredient_id": matched_ing.id, "movement_type": mv_type.value, "quantity": qty_str}
            ),
            status=PendingActionStatus.PENDING,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
        db.add(action)
        db.commit()
        db.refresh(action)
        return {
            "assistant": "staff",
            "intent": "action_proposed",
            "answer": f"Action proposée : {summary}. Confirmez-la pour l'exécuter.",
            "data": {"action_id": action.id, "action_type": action.action_type, "summary": summary, "requires_confirmation": True},
            "suggestions": [],
        }

    # 3. Modification du prix d'un produit (ex. "Change le prix du Fraisier à 18000")
    if "prix" in norm and any(w in norm for w in ("change", "modifie", "met", "passe")):
        if not _staff_has_role(staff, "admin"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Seul un administrateur peut modifier le prix d'un produit.",
                "data": {"authorized": False},
                "suggestions": [],
            }
        products = list(db.scalars(select(Product).where(Product.is_active.is_(True))).all())
        matched_prod = next((p for p in products if _normalize(p.name) in norm), None)
        nums = NUMBER_RE.findall(norm)
        if matched_prod is None or not nums:
            return {
                "assistant": "staff",
                "intent": "action_clarification_needed",
                "answer": "Précisez le nom exact du produit et le nouveau prix en FCFA.",
                "data": {},
                "suggestions": [],
            }
        new_price_str = nums[-1].replace(",", ".")
        if Decimal(new_price_str) <= Decimal("0.00"):
            return {
                "assistant": "staff",
                "intent": "action_validation_error",
                "answer": "Le nouveau prix doit être strictement supérieur à 0 FCFA.",
                "data": {},
                "suggestions": [],
            }
        summary = f"Modifier le prix de {matched_prod.name} de {float(matched_prod.base_price):.0f} à {new_price_str} FCFA"
        action = AssistantPendingAction(
            user_id=staff.id,
            action_type="update_product_price",
            summary=summary,
            payload_json=json.dumps({"product_id": matched_prod.id, "new_price": new_price_str}),
            status=PendingActionStatus.PENDING,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
        db.add(action)
        db.commit()
        db.refresh(action)
        return {
            "assistant": "staff",
            "intent": "action_proposed",
            "answer": f"Action proposée : {summary}. Confirmez-la pour l'exécuter.",
            "data": {"action_id": action.id, "action_type": action.action_type, "summary": summary, "requires_confirmation": True},
            "suggestions": [],
        }

    return None


def confirm_staff_action(db: Session, action_id: int, staff: User) -> dict[str, Any]:
    """Exécute une action en attente après validation explicite de son auteur."""
    stmt = select(AssistantPendingAction).where(AssistantPendingAction.id == action_id)
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    action = db.scalar(stmt)
    if action is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Action introuvable")
    if action.user_id != staff.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Seul l'auteur de la demande peut confirmer cette action",
        )
    if action.status != PendingActionStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cette action ne peut plus être confirmée (statut : {action.status.value})",
        )
    if _ensure_aware(action.expires_at) < datetime.now(timezone.utc):
        action.status = PendingActionStatus.EXPIRED
        db.commit()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cette action a expiré")

    payload = json.loads(action.payload_json)
    result_details: dict[str, Any] = {}

    # Revérification stricte des rôles RBAC au moment de l'exécution (protection TOCTOU)
    required_roles_by_action: dict[str, tuple[str, ...]] = {
        "update_order_status": ("commercial", "production"),
        "stock_movement": ("stocks_finances", "production"),
        "update_product_price": ("admin",),
    }
    required_roles = required_roles_by_action.get(action.action_type)
    if required_roles is not None and not _staff_has_role(staff, *required_roles):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Vos permissions actuelles ne permettent plus d'exécuter cette action",
        )

    if action.action_type == "update_order_status":
        order = order_service.transition_order_status(
            db=db,
            order_id=int(payload["order_id"]),
            new_status=OrderStatus(payload["new_status"]),
            staff_user_id=staff.id,
        )
        result_details = {"order_id": order.id, "reference": order.reference, "status": order.status.value}
    elif action.action_type == "stock_movement":
        mv = inventory_service.apply_stock_movement(
            db=db,
            payload=StockMovementCreate(
                ingredient_id=int(payload["ingredient_id"]),
                movement_type=StockMovementType(payload["movement_type"]),
                quantity=Decimal(str(payload["quantity"])),
                reason="Saisie via assistant personnel",
            ),
            staff_user_id=staff.id,
        )
        result_details = {"movement_id": mv.id, "ingredient_id": mv.ingredient_id, "quantity": float(mv.quantity)}
    elif action.action_type == "update_product_price":
        product = db.get(Product, int(payload["product_id"]))
        if product is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")
        old_price = product.base_price
        product.base_price = Decimal(str(payload["new_price"])).quantize(Decimal("0.01"))
        db.add(
            AuditLog(
                user_id=staff.id,
                action="assistant_update_product_price",
                entity_type="product",
                entity_id=str(product.id),
                details=f"{old_price} vers {product.base_price}",
            )
        )
        result_details = {"product_id": product.id, "base_price": float(product.base_price)}
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Type d'action non supporté")

    action.status = PendingActionStatus.CONFIRMED
    db.commit()
    return {
        "action_id": action.id,
        "status": action.status.value,
        "summary": action.summary,
        "result": result_details,
    }


def cancel_staff_action(db: Session, action_id: int, staff: User) -> dict[str, Any]:
    """Annule une action en attente proposée par l'assistant interne."""
    action = db.get(AssistantPendingAction, action_id)
    if action is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Action introuvable")
    if action.user_id != staff.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Seul l'auteur de la demande peut annuler cette action",
        )
    if action.status != PendingActionStatus.PENDING:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Action déjà traitée")
    action.status = PendingActionStatus.CANCELLED
    db.commit()
    return {"action_id": action.id, "status": action.status.value}


def purge_expired_assistant_records(db: Session) -> dict[str, int]:
    """Supprime les sessions conversationnelles et actions en attente expirées."""
    from sqlalchemy import CursorResult, delete
    from typing import cast

    now_utc = datetime.now(timezone.utc)
    res_sessions = cast(
        CursorResult[Any],
        db.execute(delete(AssistantSession).where(AssistantSession.expires_at < now_utc)),
    )
    res_actions = cast(
        CursorResult[Any],
        db.execute(delete(AssistantPendingAction).where(AssistantPendingAction.expires_at < now_utc)),
    )
    db.commit()
    return {
        "purged_sessions": int(res_sessions.rowcount or 0),
        "purged_actions": int(res_actions.rowcount or 0),
    }

