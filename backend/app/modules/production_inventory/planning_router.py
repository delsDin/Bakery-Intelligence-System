"""Routes REST du planning de fabrication atelier.

Expose la gestion des capacités journalières, la planification des fournées,
l'affectation aux opérateurs, le suivi étape par étape et la génération
automatique depuis les commandes actives.
"""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.database import get_db
from app.core.modules import require_module
from app.models import (
    ProductionBatch,
    ProductionBatchStatus,
    ProductionDailyCapacity,
    ProductionSlot,
    User,
)
from app.modules.production_inventory.permissions import (
    PRODUCTION_PLANNING_MANAGE,
    PRODUCTION_PLANNING_READ,
)
from app.modules.production_inventory.planning_schemas import (
    GenerateBatchesFromOrdersOut,
    GenerateBatchesFromOrdersRequest,
    ProductionBatchCreate,
    ProductionBatchOut,
    ProductionBatchStatusUpdate,
    ProductionBatchUpdate,
    ProductionDailyCapacityOut,
    ProductionDailyCapacityUpsert,
    ProductionDailySummaryOut,
    ProductionStepUpdate,
)
from app.modules.production_inventory.planning_service import (
    compute_daily_summary,
    create_production_batch,
    generate_batches_from_orders,
    serialize_batch,
    transition_production_batch_status,
    update_production_batch,
    update_production_step,
    upsert_daily_capacity,
)

router = APIRouter(
    prefix="/api/production",
    tags=["Planning de Production"],
    dependencies=[Depends(require_module("production_inventory"))],
)


@router.get("/capacities", response_model=list[ProductionDailyCapacityOut])
def list_daily_capacities(
    start_date: date | None = None,
    end_date: date | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(PRODUCTION_PLANNING_READ)),
):
    """Liste les capacités journalières configurées pour l'atelier."""
    query = select(ProductionDailyCapacity)
    if start_date is not None:
        query = query.where(ProductionDailyCapacity.production_date >= start_date)
    if end_date is not None:
        query = query.where(ProductionDailyCapacity.production_date <= end_date)
    return list(
        db.scalars(
            query.order_by(ProductionDailyCapacity.production_date.asc()).offset(skip).limit(limit)
        ).all()
    )


@router.put("/capacities/{production_date}", response_model=ProductionDailyCapacityOut)
def set_daily_capacity(
    production_date: date,
    payload: ProductionDailyCapacityUpsert,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(PRODUCTION_PLANNING_MANAGE)),
):
    """Crée ou met à jour la capacité journalière de l'atelier pour une date."""
    return upsert_daily_capacity(db, production_date, payload, actor=current_user)


@router.get("/planning/daily-summary", response_model=ProductionDailySummaryOut)
def get_daily_planning_summary(
    production_date: date = Query(..., description="Date de production au format YYYY-MM-DD"),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(PRODUCTION_PLANNING_READ)),
):
    """Retourne la synthèse de charge, capacité restante et répartition par opérateur."""
    return compute_daily_summary(db, production_date)


@router.post(
    "/planning/generate-from-orders",
    response_model=GenerateBatchesFromOrdersOut,
    status_code=status.HTTP_201_CREATED,
)
def generate_planning_from_orders(
    payload: GenerateBatchesFromOrdersRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(PRODUCTION_PLANNING_MANAGE)),
):
    """Génère automatiquement les fournées manquantes à partir des commandes actives."""
    return generate_batches_from_orders(db, payload, actor=current_user)


@router.get("/batches", response_model=list[ProductionBatchOut])
def list_production_batches(
    production_date: date | None = None,
    batch_status: ProductionBatchStatus | None = Query(default=None, alias="status"),
    slot: ProductionSlot | None = None,
    assigned_user_id: int | None = None,
    product_id: int | None = None,
    order_id: int | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(PRODUCTION_PLANNING_READ)),
):
    """Liste les fournées atelier avec filtres multi-critères et pagination."""
    query = select(ProductionBatch)
    if production_date is not None:
        query = query.where(ProductionBatch.production_date == production_date)
    if batch_status is not None:
        query = query.where(ProductionBatch.status == batch_status)
    if slot is not None:
        query = query.where(ProductionBatch.slot == slot)
    if assigned_user_id is not None:
        query = query.where(ProductionBatch.assigned_user_id == assigned_user_id)
    if product_id is not None:
        query = query.where(ProductionBatch.product_id == product_id)
    if order_id is not None:
        query = query.where(ProductionBatch.order_id == order_id)

    batches = list(
        db.scalars(
            query.order_by(
                ProductionBatch.production_date.asc(),
                ProductionBatch.priority.asc(),
                ProductionBatch.id.asc(),
            )
            .offset(skip)
            .limit(limit)
        ).all()
    )
    return [serialize_batch(batch) for batch in batches]


@router.post("/batches", response_model=ProductionBatchOut, status_code=status.HTTP_201_CREATED)
def create_batch(
    payload: ProductionBatchCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(PRODUCTION_PLANNING_MANAGE)),
):
    """Crée une nouvelle fournée planifiée dans l'atelier."""
    batch = create_production_batch(db, payload, actor=current_user)
    return serialize_batch(batch)


@router.get("/batches/{batch_id}", response_model=ProductionBatchOut)
def get_batch_detail(
    batch_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(PRODUCTION_PLANNING_READ)),
):
    """Retourne le détail complet d'une fournée et de ses étapes."""
    batch = db.get(ProductionBatch, batch_id)
    if batch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fournée introuvable")
    return serialize_batch(batch)


@router.patch("/batches/{batch_id}", response_model=ProductionBatchOut)
def patch_batch(
    batch_id: int,
    payload: ProductionBatchUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(PRODUCTION_PLANNING_MANAGE)),
):
    """Met à jour les paramètres d'une fournée non terminée."""
    batch = update_production_batch(db, batch_id, payload, actor=current_user)
    return serialize_batch(batch)


@router.post("/batches/{batch_id}/status", response_model=ProductionBatchOut)
def update_batch_status(
    batch_id: int,
    payload: ProductionBatchStatusUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(PRODUCTION_PLANNING_MANAGE)),
):
    """Fait évoluer le statut d'une fournée (démarrage, clôture ou annulation)."""
    batch = transition_production_batch_status(db, batch_id, payload, actor=current_user)
    return serialize_batch(batch)


@router.patch("/batches/{batch_id}/steps/{step_id}", response_model=ProductionBatchOut)
def patch_batch_step(
    batch_id: int,
    step_id: int,
    payload: ProductionStepUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(PRODUCTION_PLANNING_MANAGE)),
):
    """Met à jour l'avancement ou l'affectation d'une étape de fabrication."""
    batch = update_production_step(db, batch_id, step_id, payload, actor=current_user)
    return serialize_batch(batch)

