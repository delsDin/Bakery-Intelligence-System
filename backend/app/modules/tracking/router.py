"""Routeur REST pour le suivi comportemental et les analyses d'engagement.

Expose la collecte unitaire et par lot d'événements comportementaux (ouverts
aux visiteurs anonymes et clients connectés avec rate limiting), le rattachement
d'une session anonyme à un client authentifié, et les tableaux de bord d'analyse
réservés au personnel commercial et administrateur.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, get_optional_customer, require_permission
from app.core.database import get_db
from app.core.modules import require_module
from app.core.rate_limit import tracking_rate_limiter
from app.models import Customer, User
from app.modules.tracking.permissions import TRACKING_ANALYTICS_READ
from app.modules.tracking.schemas import (
    AnonymizeBehaviorOut,
    BehaviorAnalyticsSummaryOut,
    BehaviorBatchOut,
    BehaviorEventBatchCreate,
    BehaviorEventCreate,
    BehaviorEventOut,
    CustomerBehaviorProfileOut,
    LinkSessionOut,
    LinkSessionRequest,
)
from app.modules.tracking import service as behavior_service

router = APIRouter(prefix="/api/tracking", tags=["Suivi Comportemental"], dependencies=[Depends(require_module("tracking"))])


def _extract_client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@router.post("/events", response_model=BehaviorEventOut, status_code=status.HTTP_201_CREATED)
def track_single_event(
    payload: BehaviorEventCreate,
    request: Request,
    db: Session = Depends(get_db),
    customer: Customer | None = Depends(get_optional_customer),
):
    """Enregistre un événement comportemental (vue, temps passé, clic, recherche, panier)."""
    key = f"tracking:{_extract_client_ip(request)}"
    tracking_rate_limiter.check(key, detail="Trop d'événements de suivi envoyés. Réessayez dans un instant.")
    tracking_rate_limiter.record_failure(key)
    return behavior_service.record_behavior_event(
        db=db,
        payload=payload,
        customer_id=customer.id if customer else None,
    )


@router.post("/events/batch", response_model=BehaviorBatchOut, status_code=status.HTTP_201_CREATED)
def track_batch_events(
    payload: BehaviorEventBatchCreate,
    request: Request,
    db: Session = Depends(get_db),
    customer: Customer | None = Depends(get_optional_customer),
):
    """Enregistre jusqu'à 50 événements comportementaux en une seule requête."""
    key = f"tracking:{_extract_client_ip(request)}"
    tracking_rate_limiter.check(key, detail="Trop d'événements de suivi envoyés. Réessayez dans un instant.")
    tracking_rate_limiter.record_failure(key)
    count = behavior_service.record_behavior_batch(
        db=db,
        events=payload.events,
        customer_id=customer.id if customer else None,
    )
    return BehaviorBatchOut(recorded_count=count)


@router.post("/link-session", response_model=LinkSessionOut)
def link_anonymous_session(
    payload: LinkSessionRequest,
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Rattache les événements anonymes d'une session navigateur au client connecté."""
    linked = behavior_service.link_session_to_customer(
        db=db,
        session_id=payload.session_id,
        customer_id=customer.id,
    )
    return LinkSessionOut(
        session_id=payload.session_id,
        customer_id=customer.id,
        linked_events_count=linked,
    )


@router.delete("/me", response_model=AnonymizeBehaviorOut)
def anonymize_my_behavior_history(
    db: Session = Depends(get_db),
    customer: Customer = Depends(get_current_customer),
):
    """Anonymise à la demande l'historique comportemental du client connecté (RGPD)."""
    count = behavior_service.anonymize_customer_behavior(db=db, customer_id=customer.id)
    return AnonymizeBehaviorOut(customer_id=customer.id, anonymized_events_count=count)


@router.get("/analytics/summary", response_model=BehaviorAnalyticsSummaryOut)
def get_behavior_summary(
    days: int = Query(default=30, ge=1, le=365),
    top_n: int = Query(default=10, ge=1, le=50),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(TRACKING_ANALYTICS_READ)),
):
    """Retourne les statistiques globales de consultation, temps passé, clics et conversion."""
    return behavior_service.get_behavior_analytics_summary(db=db, days=days, top_n=top_n)


@router.get("/analytics/customers/{customer_id}", response_model=CustomerBehaviorProfileOut)
def get_customer_behavior(
    customer_id: int,
    days: int = Query(default=90, ge=1, le=365),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(TRACKING_ANALYTICS_READ)),
):
    """Retourne le profil comportemental et les centres d'intérêt d'un client."""
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client introuvable")
    return behavior_service.get_customer_behavior_profile(db=db, customer=customer, days=days)

