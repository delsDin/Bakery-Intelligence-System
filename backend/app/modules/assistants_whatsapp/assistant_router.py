"""Routeur REST exposant les deux assistants intelligents (client et personnel).

Fournit deux points d'entrée distincts :
1. POST /api/assistant/customer : accessible aux visiteurs publics et aux
   clients authentifiés (avec personnalisation sur leurs propres données).
2. POST /api/assistant/staff : strictement réservé au personnel authentifié,
   avec filtrage automatique des données selon les rôles RBAC du compte.
"""

from typing import Any

import jwt
from fastapi import APIRouter, Depends, Query, Request
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import bearer_scheme, require_permission
from app.core.database import get_db
from app.core.modules import require_module
from app.core.rate_limit import assistant_rate_limiter
from app.core.security import decode_access_token
from app.models import AssistantPendingAction, AuditLog, Customer, PendingActionStatus, User
from app.modules.assistants_whatsapp import (
    actions_service as assistant_actions_service,
    assistant_service,
    customer_memory_service,
    escalation_service,
    llm_orchestrator,
)
from app.modules.assistants_whatsapp.permissions import ASSISTANT_STAFF_USE
from app.modules.core_auth.permissions import CORE_SETTINGS_MANAGE

router = APIRouter(prefix="/api/assistant", tags=["Assistants Intelligents"], dependencies=[Depends(require_module("assistants_whatsapp"))])


class AssistantQuestionRequest(BaseModel):
    """Question envoyée à l'un des assistants intelligents."""

    question: str = Field(min_length=2, max_length=500)


class AssistantAnswerOut(BaseModel):
    """Réponse structurée retournée par un assistant intelligent."""

    assistant: str
    intent: str
    answer: str
    data: dict[str, Any] = {}
    suggestions: list[str] = []


def _get_optional_customer(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> Customer | None:
    """Résout le client authentifié si un jeton client valide est présent, sinon None."""
    if credentials is None:
        return None
    try:
        payload = decode_access_token(credentials.credentials, expected_type="access")
    except jwt.PyJWTError:
        return None
    if payload.get("account_type") != "customer":
        return None
    customer = db.get(Customer, int(payload["sub"]))
    if customer is None or not customer.is_active or payload.get("tv") != customer.token_version:
        return None
    return customer


@router.post("/customer", response_model=AssistantAnswerOut)
def ask_customer_assistant(
    payload: AssistantQuestionRequest,
    request: Request,
    db: Session = Depends(get_db),
    customer: Customer | None = Depends(_get_optional_customer),
):
    """Interroge l'assistant destiné aux visiteurs et aux clients de la boutique sous rate limiting."""
    forwarded = request.headers.get("X-Forwarded-For")
    client_ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "unknown")
    rate_key = f"customer_assistant:{client_ip}"
    assistant_rate_limiter.check(rate_key, detail="Trop de requêtes vers l'assistant. Veuillez patienter.")
    assistant_rate_limiter.record_failure(rate_key)

    result = assistant_service.answer_customer_question(
        db=db,
        question=payload.question,
        customer=customer,
    )
    return AssistantAnswerOut(**result)


@router.post("/staff", response_model=AssistantAnswerOut)
def ask_staff_assistant(
    payload: AssistantQuestionRequest,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(ASSISTANT_STAFF_USE)),
):
    """Interroge l'assistant interne destiné au personnel de l'atelier."""
    result = assistant_service.answer_staff_question(
        db=db,
        question=payload.question,
        staff=staff,
    )
    db.add(
        AuditLog(
            user_id=staff.id,
            action="ask_staff_assistant",
            entity_type="assistant",
            entity_id=str(result["intent"]),
            details=payload.question[:200],
        )
    )
    db.commit()
    return AssistantAnswerOut(**result)


class PendingActionOut(BaseModel):
    """Action proposée par l'assistant personnel en attente de validation humaine."""

    action_id: int
    action_type: str
    summary: str
    status: str
    expires_at: str


class ActionResolutionOut(BaseModel):
    """Résultat de confirmation ou d'annulation d'une action assistant."""

    action_id: int
    status: str
    summary: str | None = None
    result: dict[str, Any] | None = None
    message: str | None = None


@router.get("/staff/actions", response_model=list[PendingActionOut])
def list_my_pending_actions(
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(ASSISTANT_STAFF_USE)),
):
    """Liste les actions en attente proposées au membre du personnel connecté (paginées)."""
    from sqlalchemy import select

    actions = list(
        db.scalars(
            select(AssistantPendingAction)
            .where(
                AssistantPendingAction.user_id == staff.id,
                AssistantPendingAction.status == PendingActionStatus.PENDING,
            )
            .order_by(AssistantPendingAction.id.desc())
            .offset(skip)
            .limit(limit)
        ).all()
    )
    return [
        {
            "action_id": a.id,
            "action_type": a.action_type,
            "summary": a.summary,
            "status": a.status.value,
            "expires_at": a.expires_at.isoformat(),
        }
        for a in actions
    ]


@router.post("/staff/actions/{action_id}/confirm", response_model=ActionResolutionOut)
def confirm_staff_action(
    action_id: int,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(ASSISTANT_STAFF_USE)),
):
    """Confirme et exécute une action précédemment proposée par l'assistant personnel."""
    return assistant_actions_service.confirm_staff_action(db=db, action_id=action_id, staff=staff)


@router.post("/staff/actions/{action_id}/cancel", response_model=ActionResolutionOut)
def cancel_staff_action(
    action_id: int,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(ASSISTANT_STAFF_USE)),
):
    """Annule une action en attente sans modifier la base de données."""
    return assistant_actions_service.cancel_staff_action(db=db, action_id=action_id, staff=staff)


class AssistantEngineStatusOut(BaseModel):
    """État opérationnel des moteurs WhatsApp hybrides (multi-LLM + métier)."""

    active_mode: str
    whatsapp_llm_enabled: bool
    whatsapp_rule_assistant_enabled: bool
    primary_provider: str
    fallback_order: list[str]
    timeout_seconds: int
    providers: dict[str, dict[str, Any]]
    metrics: dict[str, Any]


@router.get("/engine-status", response_model=AssistantEngineStatusOut)
def get_assistant_engine_status(
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CORE_SETTINGS_MANAGE)),
):
    """Retourne l'état des moteurs IA/métier, les fournisseurs LLM et les coupe-circuits."""
    return llm_orchestrator.get_engine_status(db)


@router.post("/engine-reset-circuits", response_model=AssistantEngineStatusOut)
def reset_assistant_engine_circuits(
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CORE_SETTINGS_MANAGE)),
):
    """Réinitialise manuellement les coupe-circuits des fournisseurs LLM."""
    llm_orchestrator.llm_circuit_breaker.reset()
    db.add(
        AuditLog(
            user_id=admin.id,
            action="reset_llm_circuit_breakers",
            entity_type="assistant_engine",
            entity_id="whatsapp",
        )
    )
    db.commit()
    return llm_orchestrator.get_engine_status(db)


class EscalationRecipientUpsert(BaseModel):
    """Ajout ou mise à jour d'un membre autorisé à recevoir les escalades humaines."""

    user_id: int
    notify_whatsapp: bool = True
    notify_in_app: bool = True
    is_active: bool = True


class EscalationRecipientOut(BaseModel):
    """Destinataire d'escalade humaine enregistré en base."""

    id: int
    user_id: int
    full_name: str
    email: str
    phone: str | None = None
    roles: list[str]
    notify_whatsapp: bool
    notify_in_app: bool
    is_active: bool


class EscalationRecipientDeleteOut(BaseModel):
    """Confirmation de suppression d'un destinataire d'escalade."""

    deleted: bool
    user_id: int


class HumanHandoffOut(BaseModel):
    """Prise en charge humaine active d'un client WhatsApp."""

    id: int
    customer_id: int
    customer_name: str
    customer_phone: str
    reason: str
    last_customer_message: str | None = None
    status: str
    escalated_at: str
    auto_resume_at: str


class HumanHandoffResumeOut(BaseModel):
    """Résultat de la réactivation manuelle du bot pour un client."""

    customer_id: int
    resumed_handoffs: int


@router.get("/escalation-recipients", response_model=list[EscalationRecipientOut])
def list_escalation_recipients(
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CORE_SETTINGS_MANAGE)),
):
    """Liste les membres du personnel explicitement autorisés à recevoir les escalades."""
    rows = escalation_service.list_escalation_recipients(db)
    return rows[skip : skip + limit]


@router.post("/escalation-recipients", response_model=EscalationRecipientOut)
def upsert_escalation_recipient(
    payload: EscalationRecipientUpsert,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CORE_SETTINGS_MANAGE)),
):
    """Inscrit ou met à jour un membre du personnel comme destinataire d'escalade."""
    res = escalation_service.upsert_escalation_recipient(
        db,
        user_id=payload.user_id,
        notify_whatsapp=payload.notify_whatsapp,
        notify_in_app=payload.notify_in_app,
        is_active=payload.is_active,
    )
    db.add(
        AuditLog(
            user_id=admin.id,
            action="upsert_escalation_recipient",
            entity_type="assistant_escalation_recipient",
            entity_id=str(payload.user_id),
        )
    )
    db.commit()
    return res


@router.delete("/escalation-recipients/{user_id}", response_model=EscalationRecipientDeleteOut)
def delete_escalation_recipient(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CORE_SETTINGS_MANAGE)),
):
    """Retire un membre du personnel de la liste des destinataires d'escalade."""
    deleted = escalation_service.remove_escalation_recipient(db, user_id=user_id)
    if deleted:
        db.add(
            AuditLog(
                user_id=admin.id,
                action="delete_escalation_recipient",
                entity_type="assistant_escalation_recipient",
                entity_id=str(user_id),
            )
        )
        db.commit()
    return {"deleted": deleted, "user_id": user_id}


@router.get("/handoffs", response_model=list[HumanHandoffOut])
def list_active_human_handoffs(
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ASSISTANT_STAFF_USE)),
):
    """Liste les prises en charge humaines actives (silence du bot en cours)."""
    rows = escalation_service.list_active_handoffs(db)
    return rows[skip : skip + limit]


@router.post("/handoffs/{customer_id}/resume", response_model=HumanHandoffResumeOut)
def resume_assistant_for_customer(
    customer_id: int,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(ASSISTANT_STAFF_USE)),
):
    """Réactive manuellement l'assistant WhatsApp pour un client après prise en charge humaine."""
    count = escalation_service.resume_bot_for_customer(
        db,
        customer_id=customer_id,
        resolved_by_user_id=staff.id,
    )
    db.add(
        AuditLog(
            user_id=staff.id,
            action="resume_assistant_handoff",
            entity_type="customer",
            entity_id=str(customer_id),
        )
    )
    db.commit()
    return {"customer_id": customer_id, "resumed_handoffs": count}


class ConversationMessageOut(BaseModel):
    """Message enregistré dans le fil conversationnel d'un client."""

    id: int
    customer_id: int
    channel: str
    role: str
    content: str
    created_at: str


class CustomerMemoryEraseOut(BaseModel):
    """Confirmation d'effacement RGPD de la mémoire conversationnelle d'un client."""

    customer_id: int
    deleted_messages: int
    preferences_cleared: bool


@router.get("/conversations/{customer_id}", response_model=list[ConversationMessageOut])
def get_customer_conversation_history(
    customer_id: int,
    channel: str | None = None,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(ASSISTANT_STAFF_USE)),
):
    """Consulte l'historique conversationnel persistant d'un client (paginé)."""
    return customer_memory_service.list_conversation_messages(
        db,
        customer_id=customer_id,
        channel=channel,
        skip=skip,
        limit=limit,
    )


@router.delete("/conversations/{customer_id}", response_model=CustomerMemoryEraseOut)
def erase_customer_conversation_memory(
    customer_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CORE_SETTINGS_MANAGE)),
):
    """Efface les messages et préférences mémorisées d'un client (droit à l'effacement RGPD)."""
    res = customer_memory_service.erase_customer_assistant_memory(db, customer_id=customer_id)
    db.add(
        AuditLog(
            user_id=admin.id,
            action="erase_customer_assistant_memory",
            entity_type="customer",
            entity_id=str(customer_id),
        )
    )
    db.commit()
    return res

