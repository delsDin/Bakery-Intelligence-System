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

