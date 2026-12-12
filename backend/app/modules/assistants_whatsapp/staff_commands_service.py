"""Commandes opérationnelles par grade du personnel pour l'assistant atelier.

Couvre les commandes métier spécialisées pour chaque rôle cumulable :
- livreur : tournées assignées (sans exposer le PIN), démarrage et confirmation PIN ;
- production : planning du jour, démarrage/clôture de fournées, commandes à préparer ;
- commercial : détail commande, fiche client ;
- stocks_finances : impayés clients, encaissements du jour, dépenses du mois, précision prévisions ;
- admin : métriques système, statut canaux, génération planning, actions en attente.
"""

from datetime import date, datetime, timezone
from decimal import Decimal
import hmac
import re
import unicodedata
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.modules import module_registry
from app.core.observability import operational_metrics
from app.core.rate_limit import login_rate_limiter
from app.core.security import normalize_phone
from app.models import (
    AssistantPendingAction,
    AuditLog,
    Courier,
    Customer,
    Delivery,
    DeliveryStatus,
    Expense,
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    PendingActionStatus,
    ProductionBatch,
    ProductionBatchStatus,
    ShopSettings,
    User,
)
from app.modules.analytics_ml import ml_service
from app.modules.assistants_whatsapp import llm_orchestrator
from app.modules.catalog.service import get_media_root
from app.modules.orders import service as order_service
from app.modules.customers import notification_service
from app.modules.deliveries.service import tracking_hub
from app.modules.payments import provider_service
from app.modules.production_inventory import planning_service
from app.modules.production_inventory.planning_schemas import (
    GenerateBatchesFromOrdersRequest,
    ProductionBatchStatusUpdate,
)
from app.modules.referrals import service as referral_service

ORDER_REF_RE = re.compile(r"CMD-\d{8}-[A-Z0-9]+", re.IGNORECASE)
ID_RE = re.compile(r"#?(\d+)")
DELIVER_PIN_RE = re.compile(r"livrer\s+#?(\d+)\s+pin\s+(\d{6})", re.IGNORECASE)
START_DELIVERY_RE = re.compile(r"demarrer\s+livraison\s+#?(\d+)", re.IGNORECASE)
START_BATCH_RE = re.compile(r"demarrer\s+fournee\s+#?(\d+)", re.IGNORECASE)
COMPLETE_BATCH_RE = re.compile(
    r"terminer\s+fournee\s+#?(\d+)(?:\s+produit\s+(\d+))?(?:\s+perte\s+(\d+))?",
    re.IGNORECASE,
)
ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


def _normalize(text: str) -> str:
    """Supprime les accents et met la chaîne en minuscules."""
    decomposed = unicodedata.normalize("NFD", text.lower().strip())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _has_role(staff: User, *allowed: str) -> bool:
    """Indique si l'utilisateur possède admin ou l'un des rôles autorisés."""
    roles = staff.role_codes
    return "admin" in roles or bool(roles & set(allowed))


def try_handle_courier_command(
    db: Session,
    *,
    command_text: str,
    staff: User,
) -> dict[str, Any] | None:
    """Traite les commandes de tournée réservées au grade livreur (et admin)."""
    if not _has_role(staff, "livreur") or not module_registry.is_enabled("deliveries"):
        return None

    norm = _normalize(command_text)
    courier = db.scalar(select(Courier).where(Courier.user_id == staff.id, Courier.is_active.is_(True)))

    # 1. Mes livraisons assignées du jour (sans jamais exposer le code PIN)
    if any(kw in norm for kw in ("mes livraisons", "ma tournee", "tournee")):
        stmt = select(Delivery).where(
            Delivery.status.in_([DeliveryStatus.PENDING, DeliveryStatus.ASSIGNED, DeliveryStatus.IN_TRANSIT])
        )
        if "admin" not in staff.role_codes:
            if courier is None:
                return {
                    "assistant": "staff",
                    "intent": "courier_deliveries",
                    "answer": "Aucune fiche livreur n'est associée à votre compte.",
                    "data": {"deliveries": []},
                }
            stmt = stmt.where(Delivery.courier_id == courier.id)

        deliveries = list(db.scalars(stmt.order_by(Delivery.id.asc()).limit(10)).all())
        if not deliveries:
            return {
                "assistant": "staff",
                "intent": "courier_deliveries",
                "answer": "Aucune livraison active ne vous est assignée pour le moment.",
                "data": {"deliveries": []},
            }
        lines = ", ".join(
            f"#{d.id} ({d.status.value}) {d.address} - {d.recipient_name or ''} ({d.recipient_phone or ''})"
            for d in deliveries
        )
        return {
            "assistant": "staff",
            "intent": "courier_deliveries",
            "answer": f"Livraisons actives ({len(deliveries)}) : {lines}.",
            "data": {
                "deliveries": [
                    {
                        "delivery_id": d.id,
                        "order_id": d.order_id,
                        "status": d.status.value,
                        "address": d.address,
                        "recipient_name": d.recipient_name,
                        "recipient_phone": d.recipient_phone,
                    }
                    for d in deliveries
                ]
            },
        }

    # 2. Démarrer une livraison (#id)
    start_match = START_DELIVERY_RE.search(norm)
    if start_match:
        delivery_id = int(start_match.group(1))
        delivery = db.scalar(select(Delivery).where(Delivery.id == delivery_id).with_for_update())
        if delivery is None:
            return {
                "assistant": "staff",
                "intent": "courier_delivery_not_found",
                "answer": f"Livraison #{delivery_id} introuvable.",
                "data": {"delivery_id": delivery_id},
            }
        if "admin" not in staff.role_codes and (courier is None or delivery.courier_id != courier.id):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": f"La livraison #{delivery_id} n'est pas assignée à votre tournée.",
                "data": {"authorized": False},
            }
        if delivery.status not in (DeliveryStatus.PENDING, DeliveryStatus.ASSIGNED):
            return {
                "assistant": "staff",
                "intent": "courier_delivery_invalid_status",
                "answer": f"Impossible de démarrer la livraison #{delivery_id} au statut '{delivery.status.value}'.",
                "data": {"delivery_id": delivery_id, "status": delivery.status.value},
            }
        order = db.get(Order, delivery.order_id)
        if order is None or order.status not in (OrderStatus.READY, OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP):
            return {
                "assistant": "staff",
                "intent": "courier_delivery_not_ready",
                "answer": f"Impossible de démarrer la livraison #{delivery_id} : la commande n'est pas encore prête.",
                "data": {"delivery_id": delivery_id},
            }
        delivery.status = DeliveryStatus.IN_TRANSIT
        if order.status == OrderStatus.READY:
            order_service.transition_order_status(
                db,
                order.id,
                OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP,
                staff.id,
                commit=False,
            )
        db.add(
            AuditLog(
                user_id=staff.id,
                action="whatsapp_delivery_started",
                entity_type="delivery",
                entity_id=str(delivery.id),
            )
        )
        db.commit()
        return {
            "assistant": "staff",
            "intent": "courier_delivery_started",
            "answer": f"Livraison #{delivery.id} démarrée (en cours). Le client a été notifié.",
            "data": {"delivery_id": delivery.id, "status": delivery.status.value},
        }

    # 3. Confirmer une remise avec le code PIN client
    pin_match = DELIVER_PIN_RE.search(norm)
    if pin_match:
        delivery_id = int(pin_match.group(1))
        provided_pin = pin_match.group(2)
        rate_key = f"wa_pin:{staff.id}:{delivery_id}"
        try:
            login_rate_limiter.check(rate_key)
        except HTTPException:
            return {
                "assistant": "staff",
                "intent": "courier_pin_rate_limited",
                "answer": "Trop de tentatives de code PIN. Veuillez réessayer dans quelques minutes.",
                "data": {"delivery_id": delivery_id},
            }

        delivery = db.scalar(select(Delivery).where(Delivery.id == delivery_id).with_for_update())
        if delivery is None:
            return {
                "assistant": "staff",
                "intent": "courier_delivery_not_found",
                "answer": f"Livraison #{delivery_id} introuvable.",
                "data": {"delivery_id": delivery_id},
            }
        if "admin" not in staff.role_codes and (courier is None or delivery.courier_id != courier.id):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": f"La livraison #{delivery_id} n'est pas assignée à votre tournée.",
                "data": {"authorized": False},
            }
        if delivery.status in (DeliveryStatus.DELIVERED, DeliveryStatus.FAILED):
            return {
                "assistant": "staff",
                "intent": "courier_delivery_invalid_status",
                "answer": f"Impossible de confirmer la livraison #{delivery_id} au statut '{delivery.status.value}'.",
                "data": {"delivery_id": delivery_id, "status": delivery.status.value},
            }
        order = db.get(Order, delivery.order_id)
        if order is None or order.status not in (OrderStatus.READY, OrderStatus.OUT_FOR_DELIVERY_OR_PICKUP):
            return {
                "assistant": "staff",
                "intent": "courier_delivery_not_ready",
                "answer": f"Impossible de confirmer la livraison #{delivery_id} : la commande n'est pas prête ou a été annulée.",
                "data": {"delivery_id": delivery_id},
            }
        if not delivery.delivery_pin or not hmac.compare_digest(delivery.delivery_pin, provided_pin):
            login_rate_limiter.record_failure(rate_key)
            return {
                "assistant": "staff",
                "intent": "courier_pin_invalid",
                "answer": f"Code PIN incorrect pour la livraison #{delivery_id}.",
                "data": {"delivery_id": delivery_id},
            }

        login_rate_limiter.reset(rate_key)
        now = datetime.now(timezone.utc)
        delivery.status = DeliveryStatus.DELIVERED
        delivery.confirmed_at = now
        order_service.transition_order_status(
            db,
            order.id,
            OrderStatus.DELIVERED_OR_PICKED_UP,
            staff.id,
            commit=False,
            allow_delivery_direct_complete=True,
        )
        db.add(
            AuditLog(
                user_id=staff.id,
                action="whatsapp_delivery_confirmed",
                entity_type="delivery",
                entity_id=str(delivery.id),
            )
        )
        db.commit()
        return {
            "assistant": "staff",
            "intent": "courier_delivery_confirmed",
            "answer": f"Livraison #{delivery.id} confirmée avec succès. Merci.",
            "data": {"delivery_id": delivery.id, "status": delivery.status.value},
        }

    return None


def try_handle_grade_staff_command(
    db: Session,
    *,
    command_text: str,
    staff: User,
) -> dict[str, Any] | None:
    """Traite les commandes métier spécialisées par grade (production, commercial, finances, admin)."""
    courier_reply = try_handle_courier_command(db=db, command_text=command_text, staff=staff)
    if courier_reply is not None:
        return courier_reply

    norm = _normalize(command_text)
    today = datetime.now(timezone.utc).date()

    # --- GRADE PRODUCTION ---
    if any(kw in norm for kw in ("planning du jour", "mes fournees", "fournees du jour")):
        if not _has_role(staff, "production", "commercial", "stocks_finances"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas de consulter le planning de fabrication.",
                "data": {"authorized": False},
            }
        date_match = ISO_DATE_RE.search(command_text)
        try:
            target_day = date.fromisoformat(date_match.group(1)) if date_match else today
        except ValueError:
            return {
                "assistant": "staff",
                "intent": "invalid_date",
                "answer": "Date invalide. Utilisez le format AAAA-MM-JJ (ex. 2026-12-15).",
                "data": {},
            }
        summary = planning_service.compute_daily_summary(db, target_day)
        cap_part = (
            f" (capacité utilisée : {summary.utilization_percent:.0f}%)"
            if summary.utilization_percent is not None
            else ""
        )
        return {
            "assistant": "staff",
            "intent": "production_daily_planning",
            "answer": (
                f"Planning du {target_day.isoformat()} : {summary.total_batches} fournée(s) active(s) "
                f"({summary.planned_batches} planifiée(s), {summary.in_progress_batches} en cours, "
                f"{summary.completed_batches} terminée(s)), {summary.planned_units} unité(s) prévue(s){cap_part}."
            ),
            "data": summary.model_dump(mode="json"),
        }

    start_batch = START_BATCH_RE.search(norm)
    if start_batch:
        if not _has_role(staff, "production"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Seul le personnel de production ou un administrateur peut démarrer une fournée.",
                "data": {"authorized": False},
            }
        batch_id = int(start_batch.group(1))
        try:
            batch = planning_service.transition_production_batch_status(
                db,
                batch_id,
                ProductionBatchStatusUpdate(status=ProductionBatchStatus.IN_PROGRESS),
                actor=staff,
            )
            return {
                "assistant": "staff",
                "intent": "production_batch_started",
                "answer": f"Fournée #{batch.id} ({batch.batch_code}) démarrée (en cours).",
                "data": {"batch_id": batch.id, "batch_code": batch.batch_code, "status": batch.status.value},
            }
        except HTTPException as exc:
            return {"assistant": "staff", "intent": "production_batch_error", "answer": str(exc.detail), "data": {}}

    complete_batch = COMPLETE_BATCH_RE.search(norm)
    if complete_batch:
        if not _has_role(staff, "production"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Seul le personnel de production ou un administrateur peut clôturer une fournée.",
                "data": {"authorized": False},
            }
        batch_id = int(complete_batch.group(1))
        produced_qty = int(complete_batch.group(2)) if complete_batch.group(2) else None
        waste_qty = int(complete_batch.group(3)) if complete_batch.group(3) else 0
        try:
            batch = planning_service.transition_production_batch_status(
                db,
                batch_id,
                ProductionBatchStatusUpdate(
                    status=ProductionBatchStatus.COMPLETED,
                    produced_quantity=produced_qty,
                    waste_quantity=waste_qty,
                    auto_complete_steps=True,
                ),
                actor=staff,
            )
            return {
                "assistant": "staff",
                "intent": "production_batch_completed",
                "answer": (
                    f"Fournée #{batch.id} ({batch.batch_code}) terminée : "
                    f"{batch.produced_quantity} unité(s) produite(s), {batch.waste_quantity} perte(s)."
                ),
                "data": {
                    "batch_id": batch.id,
                    "batch_code": batch.batch_code,
                    "produced_quantity": batch.produced_quantity,
                    "waste_quantity": batch.waste_quantity,
                },
            }
        except HTTPException as exc:
            return {"assistant": "staff", "intent": "production_batch_error", "answer": str(exc.detail), "data": {}}

    if "commandes a preparer" in norm:
        if not _has_role(staff, "production", "commercial"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas de consulter les commandes à préparer.",
                "data": {"authorized": False},
            }
        orders = list(
            db.scalars(
                select(Order)
                .where(
                    Order.status.in_(
                        [OrderStatus.CONFIRMED, OrderStatus.PENDING_PRODUCTION, OrderStatus.IN_PREPARATION]
                    )
                )
                .order_by(Order.created_at.asc())
                .limit(10)
            ).all()
        )
        if not orders:
            return {
                "assistant": "staff",
                "intent": "orders_to_prepare",
                "answer": "Aucune commande en attente de préparation pour le moment.",
                "data": {"orders": []},
            }
        listing = ", ".join(f"{o.reference} ({o.status.value}, {len(o.items)} article(s))" for o in orders)
        return {
            "assistant": "staff",
            "intent": "orders_to_prepare",
            "answer": f"{len(orders)} commande(s) à préparer : {listing}.",
            "data": {"orders": [{"reference": o.reference, "status": o.status.value} for o in orders]},
        }

    # --- GRADE COMMERCIAL ---
    if "detail" in norm and ORDER_REF_RE.search(command_text):
        if not _has_role(staff, "commercial", "production", "stocks_finances"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas de consulter le détail d'une commande.",
                "data": {"authorized": False},
            }
        ref = ORDER_REF_RE.search(command_text).group(0).upper()  # type: ignore[union-attr]
        order = db.scalar(select(Order).where(Order.reference == ref))
        if order is None:
            return {
                "assistant": "staff",
                "intent": "order_not_found",
                "answer": f"Commande {ref} introuvable.",
                "data": {"reference": ref},
            }
        items_str = ", ".join(f"{it.quantity}x {it.product_name}" for it in order.items)
        return {
            "assistant": "staff",
            "intent": "order_detail",
            "answer": (
                f"Commande {order.reference} ({order.status.value}, {order.reception_mode.value}) : "
                f"{items_str}. Total : {float(order.total_amount):.0f} FCFA, "
                f"reste dû : {float(order.balance_due):.0f} FCFA."
            ),
            "data": {
                "reference": order.reference,
                "status": order.status.value,
                "total_amount": float(order.total_amount),
                "balance_due": float(order.balance_due),
            },
        }

    if norm.startswith("client ") and len(command_text.strip()) > 7:
        if not _has_role(staff, "commercial", "stocks_finances"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas de consulter les fiches clients.",
                "data": {"authorized": False},
            }
        query_str = command_text.strip()[7:].strip()
        target_customer: Customer | None = None
        if any(ch.isdigit() for ch in query_str):
            norm_phone = normalize_phone(query_str)
            target_customer = db.scalar(select(Customer).where(Customer.phone == norm_phone))
        if target_customer is None and query_str:
            like_pattern = f"%{query_str.lower()}%"
            target_customer = db.scalar(
                select(Customer)
                .where(
                    func.lower(Customer.first_name).like(like_pattern)
                    | func.lower(Customer.last_name).like(like_pattern)
                    | func.lower(Customer.first_name + " " + Customer.last_name).like(like_pattern)
                )
                .limit(1)
            )
        if target_customer is None:
            return {
                "assistant": "staff",
                "intent": "customer_not_found",
                "answer": f"Aucun client trouvé pour '{query_str}'.",
                "data": {},
            }
        cust_orders = list(
            db.scalars(
                select(Order).where(
                    Order.customer_id == target_customer.id,
                    Order.status.notin_([OrderStatus.CANCELLED, OrderStatus.REFUSED]),
                )
            ).all()
        )
        spent = sum((o.total_amount for o in cust_orders), Decimal("0.00"))
        wallet = target_customer.wallet_balance
        return {
            "assistant": "staff",
            "intent": "customer_profile",
            "answer": (
                f"Client {target_customer.first_name} {target_customer.last_name} ({target_customer.phone}) : "
                f"{len(cust_orders)} commande(s), total dépensé {float(spent):.0f} FCFA, "
                f"portefeuille {float(wallet):.0f} FCFA."
            ),
            "data": {
                "customer_id": target_customer.id,
                "phone": target_customer.phone,
                "orders_count": len(cust_orders),
                "total_spent": float(spent),
                "wallet_balance": float(wallet),
            },
        }

    # --- GRADE STOCKS & FINANCES ---
    if any(kw in norm for kw in ("impayes", "encaissements du jour", "depenses du mois")):
        if not _has_role(staff, "stocks_finances", "commercial"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas d'accéder aux indicateurs de trésorerie.",
                "data": {"authorized": False},
            }
        now = datetime.now(timezone.utc)
        start_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        start_month = today.replace(day=1)
        unpaid = db.scalar(
            select(func.coalesce(func.sum(Order.balance_due), Decimal("0.00"))).where(
                Order.status.notin_([OrderStatus.CANCELLED, OrderStatus.REFUSED])
            )
        ) or Decimal("0.00")
        payments_today = db.scalar(
            select(func.coalesce(func.sum(Payment.amount), Decimal("0.00"))).where(
                Payment.status == PaymentStatus.CONFIRMED,
                Payment.paid_at >= start_day,
            )
        ) or Decimal("0.00")
        can_see_expenses = _has_role(staff, "stocks_finances")
        if "depenses" in norm and not can_see_expenses:
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Seul le personnel stocks/finances ou administrateur peut consulter les dépenses.",
                "data": {"authorized": False},
            }
        expenses_month = (
            db.scalar(
                select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
                    Expense.expense_date >= start_month
                )
            )
            or Decimal("0.00")
            if can_see_expenses
            else None
        )
        answer_txt = (
            f"Trésorerie : encaissements du jour {float(payments_today):.0f} FCFA, "
            f"impayés clients {float(unpaid):.0f} FCFA"
            + (f", dépenses du mois {float(expenses_month):.0f} FCFA." if expenses_month is not None else ".")
        )
        data_out: dict[str, Any] = {
            "payments_today": float(payments_today),
            "customer_balance_due": float(unpaid),
        }
        if expenses_month is not None:
            data_out["expenses_month"] = float(expenses_month)
        return {
            "assistant": "staff",
            "intent": "finance_treasury_summary",
            "answer": answer_txt,
            "data": data_out,
        }

    if "precision previsions" in norm or "fiabilite previsions" in norm:
        if not _has_role(staff, "stocks_finances", "production", "commercial"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas de consulter la précision des prévisions.",
                "data": {"authorized": False},
            }
        report = ml_service.get_forecast_accuracy_report(db=db, limit=50)
        if report["evaluated_count"] == 0:
            return {
                "assistant": "staff",
                "intent": "forecast_accuracy_report",
                "answer": "Aucune prévision échue n'a encore été évaluée par rapport aux ventes réelles.",
                "data": report,
            }
        return {
            "assistant": "staff",
            "intent": "forecast_accuracy_report",
            "answer": (
                f"Précision sur {report['evaluated_count']} prévision(s) évaluée(s) : "
                f"MAE={report['overall_mae']}, MAPE={report['overall_mape']}%, "
                f"biais={report['mean_bias']} ({report['bias_direction']})."
            ),
            "data": report,
        }

    # --- GRADE ADMIN ---
    if any(
        kw in norm
        for kw in (
            "statut assistant",
            "activer ia",
            "desactiver ia",
            "utiliser llm",
        )
    ):
        if not _has_role(staff):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Seul un administrateur peut piloter les moteurs d'assistant WhatsApp.",
                "data": {"authorized": False},
            }
        cfg = db.get(ShopSettings, 1)
        if cfg is None:
            cfg = ShopSettings(id=1)
            db.add(cfg)
            db.flush()

        if "activer ia" in norm:
            cfg.whatsapp_llm_enabled = True
            action_label = "whatsapp_llm_enabled=true"
        elif "desactiver ia" in norm:
            cfg.whatsapp_llm_enabled = False
            action_label = "whatsapp_llm_enabled=false"
        elif "utiliser llm" in norm:
            chosen = next((p for p in llm_orchestrator.SUPPORTED_LLM_PROVIDERS if p in norm), None)
            if chosen is None:
                return {
                    "assistant": "staff",
                    "intent": "assistant_engine_error",
                    "answer": "Fournisseur LLM invalide. Valeurs acceptées : gemini, openai, anthropic, custom.",
                    "data": {},
                }
            cfg.whatsapp_llm_primary_provider = chosen
            cfg.whatsapp_llm_enabled = True
            action_label = f"whatsapp_llm_primary_provider={chosen}"
        else:
            action_label = None

        if action_label is not None:
            db.add(
                AuditLog(
                    user_id=staff.id,
                    action="update_whatsapp_assistant_engine",
                    entity_type="shop_settings",
                    entity_id="1",
                    details=action_label,
                )
            )
            db.commit()

        eng = llm_orchestrator.get_engine_status(db)
        return {
            "assistant": "staff",
            "intent": "assistant_engine_status",
            "answer": (
                f"Assistant WhatsApp : mode '{eng['active_mode']}', "
                f"IA={'ON' if eng['whatsapp_llm_enabled'] else 'OFF'} "
                f"(principal: {eng['primary_provider']})."
            ),
            "data": eng,
        }

    if any(kw in norm for kw in ("sante systeme", "metriques", "statut canaux")):
        if not _has_role(staff):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Seul un administrateur peut consulter les métriques système et l'état des canaux.",
                "data": {"authorized": False},
            }
        metrics = operational_metrics.snapshot(
            db=db,
            media_dir=get_media_root(),
            active_ws_connections=tracking_hub.active_connections_count(),
        )
        channels = notification_service.get_channels_status()
        mm = provider_service.get_mobile_money_provider_status()
        return {
            "assistant": "staff",
            "intent": "system_health_metrics",
            "answer": (
                f"Système ({metrics['environment']}) : {metrics['http_requests_total']} requêtes, "
                f"taux 5xx {metrics['error_rate_5xx_pct']}%, WS actifs {metrics['active_websocket_connections']}, "
                f"WhatsApp {channels['whatsapp']['mode']}, Mobile Money {mm['mode']}."
            ),
            "data": {"metrics": metrics, "channels": channels, "mobile_money": mm},
        }

    if "generer planning" in norm:
        if not _has_role(staff, "production"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Seul un administrateur ou responsable production peut générer le planning.",
                "data": {"authorized": False},
            }
        date_match = ISO_DATE_RE.search(command_text)
        try:
            target_day = date.fromisoformat(date_match.group(1)) if date_match else today
        except ValueError:
            return {
                "assistant": "staff",
                "intent": "invalid_date",
                "answer": "Date invalide. Utilisez le format AAAA-MM-JJ (ex. 2026-12-15).",
                "data": {},
            }
        res = planning_service.generate_batches_from_orders(
            db,
            GenerateBatchesFromOrdersRequest(production_date=target_day),
            actor=staff,
        )
        return {
            "assistant": "staff",
            "intent": "production_planning_generated",
            "answer": (
                f"Génération planning du {target_day.isoformat()} : "
                f"{res.created_count} fournée(s) créée(s), {res.skipped_products_count} déjà couverte(s)."
            ),
            "data": res.model_dump(mode="json"),
        }

    if any(kw in norm for kw in ("escalades", "prises en charge", "handoffs")):
        if not _has_role(staff, "commercial"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Seul le personnel commercial ou administrateur peut consulter les escalades actives.",
                "data": {"authorized": False},
            }
        from app.modules.assistants_whatsapp import escalation_service

        active_list = escalation_service.list_active_handoffs(db)
        if not active_list:
            return {
                "assistant": "staff",
                "intent": "handoffs_list",
                "answer": "Aucune prise en charge humaine active en ce moment.",
                "data": {"count": 0, "handoffs": []},
            }
        lines = [
            f"- {h['customer_name']} ({h['customer_phone']}) : {h['reason']}"
            for h in active_list[:10]
        ]
        return {
            "assistant": "staff",
            "intent": "handoffs_list",
            "answer": f"Prises en charge humaines actives ({len(active_list)}) :\n" + "\n".join(lines),
            "data": {"count": len(active_list), "handoffs": active_list[:10]},
        }

    if norm.startswith("rendre "):
        if not _has_role(staff, "commercial"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Seul le personnel commercial ou administrateur peut réactiver l'assistant pour un client.",
                "data": {"authorized": False},
            }
        from app.modules.assistants_whatsapp import escalation_service

        raw_target = command_text.strip().split(maxsplit=1)[1].strip()
        target_phone = normalize_phone(raw_target if raw_target.startswith("+") else f"+{raw_target}")
        digits_tail = re.sub(r"\D", "", raw_target)[-8:]
        cust = db.scalar(select(Customer).where(Customer.phone == target_phone))
        if cust is None and len(digits_tail) >= 8:
            cust = db.scalar(select(Customer).where(Customer.phone.like(f"%{digits_tail}")).limit(1))
        if cust is None:
            return {
                "assistant": "staff",
                "intent": "handoff_customer_not_found",
                "answer": f"Aucun client trouvé pour le numéro {target_phone}.",
                "data": {"phone": target_phone},
            }
        resumed = escalation_service.resume_bot_for_customer(
            db,
            customer_id=cust.id,
            resolved_by_user_id=staff.id,
        )
        if resumed > 0:
            db.add(
                AuditLog(
                    user_id=staff.id,
                    action="resume_whatsapp_handoff",
                    entity_type="customer",
                    entity_id=str(cust.id),
                    details=f"resumed_handoffs={resumed}",
                )
            )
            db.commit()
        return {
            "assistant": "staff",
            "intent": "handoff_resumed",
            "answer": (
                f"Assistant réactivé pour {cust.first_name} {cust.last_name} ({cust.phone})."
                if resumed > 0
                else f"Aucune prise en charge humaine active pour {cust.phone}."
            ),
            "data": {"customer_id": cust.id, "resumed_handoffs": resumed},
        }

    if norm.startswith("repondre "):
        if not _has_role(staff, "commercial"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Seul le personnel commercial ou administrateur peut répondre directement à un client.",
                "data": {"authorized": False},
            }
        from app.models import AssistantConversationMessage
        from app.modules.assistants_whatsapp import whatsapp_service

        parts = command_text.strip().split(maxsplit=2)
        if len(parts) < 3 or not parts[2].strip():
            return {
                "assistant": "staff",
                "intent": "handoff_reply_usage",
                "answer": "Format attendu : /atelier repondre <numero> <votre message>",
                "data": {},
            }
        raw_phone = parts[1].strip()
        msg_text = parts[2].strip()
        target_phone = normalize_phone(raw_phone if raw_phone.startswith("+") else f"+{raw_phone}")
        digits_tail = re.sub(r"\D", "", raw_phone)[-8:]
        cust = db.scalar(select(Customer).where(Customer.phone == target_phone))
        if cust is None and len(digits_tail) >= 8:
            cust = db.scalar(select(Customer).where(Customer.phone.like(f"%{digits_tail}")).limit(1))
        if cust is None:
            return {
                "assistant": "staff",
                "intent": "handoff_customer_not_found",
                "answer": f"Aucun client trouvé pour le numéro {target_phone}.",
                "data": {"phone": target_phone},
            }
        whatsapp_service.send_whatsapp_message(
            db=db,
            customer=cust,
            message=msg_text,
            title=f"Réponse humaine ({staff.full_name})",
        )
        db.add(
            AssistantConversationMessage(
                customer_id=cust.id,
                channel="whatsapp",
                role="assistant",
                content=f"[Réponse atelier - {staff.full_name}] {msg_text}"[:2000],
            )
        )
        db.add(
            AuditLog(
                user_id=staff.id,
                action="whatsapp_human_reply",
                entity_type="customer",
                entity_id=str(cust.id),
                details=msg_text[:200],
            )
        )
        db.commit()
        return {
            "assistant": "staff",
            "intent": "handoff_human_reply_sent",
            "answer": f"Message transmis au client {cust.first_name} {cust.last_name} ({cust.phone}).",
            "data": {"customer_id": cust.id, "phone": cust.phone},
        }

    if "actions en attente" in norm:
        pending = list(
            db.scalars(
                select(AssistantPendingAction)
                .where(
                    AssistantPendingAction.status == PendingActionStatus.PENDING,
                    AssistantPendingAction.user_id == staff.id,
                )
                .order_by(AssistantPendingAction.id.desc())
                .limit(10)
            ).all()
        )
        if not pending:
            return {
                "assistant": "staff",
                "intent": "pending_actions_list",
                "answer": "Vous n'avez aucune action en attente de confirmation.",
                "data": {"actions": []},
            }
        listing = ", ".join(f"#{a.id} ({a.summary})" for a in pending)
        return {
            "assistant": "staff",
            "intent": "pending_actions_list",
            "answer": f"Actions en attente ({len(pending)}) : {listing}.",
            "data": {"actions": [{"id": a.id, "summary": a.summary} for a in pending]},
        }

    return None
