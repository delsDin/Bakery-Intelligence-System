"""Schémas Pydantic du planning de fabrication atelier."""

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.modules.production_inventory.planning_models import (
    ProductionBatchStatus,
    ProductionSlot,
    ProductionStepStatus,
)


class ProductionDailyCapacityUpsert(BaseModel):
    """Données de création ou mise à jour de capacité journalière atelier."""

    max_units: int = Field(gt=0)
    max_batches: int = Field(default=20, gt=0)
    notes: str | None = Field(default=None, max_length=1000)


class ProductionDailyCapacityOut(BaseModel):
    """Représentation d'une capacité journalière configurée."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    production_date: date
    max_units: int
    max_batches: int
    notes: str | None
    created_at: datetime
    updated_at: datetime


class ProductionStepInput(BaseModel):
    """Définition d'une étape lors de la création d'une fournée."""

    title: str = Field(min_length=2, max_length=150)
    assigned_user_id: int | None = None
    estimated_minutes: int | None = Field(default=None, gt=0)
    notes: str | None = Field(default=None, max_length=1000)


class ProductionStepUpdate(BaseModel):
    """Mise à jour de l'avancement ou de l'affectation d'une étape."""

    status: ProductionStepStatus | None = None
    assigned_user_id: int | None = None
    estimated_minutes: int | None = Field(default=None, gt=0)
    notes: str | None = Field(default=None, max_length=1000)


class ProductionStepOut(BaseModel):
    """Détail d'une étape de fabrication."""

    id: int
    batch_id: int
    step_order: int
    title: str
    assigned_user_id: int | None
    assigned_user_name: str | None
    status: ProductionStepStatus
    estimated_minutes: int | None
    started_at: datetime | None
    completed_at: datetime | None
    notes: str | None


class ProductionBatchCreate(BaseModel):
    """Création d'une fournée planifiée dans l'atelier."""

    production_date: date
    slot: ProductionSlot = ProductionSlot.MORNING
    product_id: int
    order_id: int | None = None
    assigned_user_id: int | None = None
    planned_quantity: int = Field(gt=0)
    priority: int = Field(default=3, ge=1, le=5)
    notes: str | None = Field(default=None, max_length=1000)
    steps: list[ProductionStepInput] | None = None
    force_over_capacity: bool = False


class ProductionBatchUpdate(BaseModel):
    """Modification des paramètres d'une fournée non terminée."""

    production_date: date | None = None
    slot: ProductionSlot | None = None
    assigned_user_id: int | None = None
    planned_quantity: int | None = Field(default=None, gt=0)
    priority: int | None = Field(default=None, ge=1, le=5)
    notes: str | None = Field(default=None, max_length=1000)
    force_over_capacity: bool = False


class ProductionBatchStatusUpdate(BaseModel):
    """Transition de statut d'une fournée atelier."""

    status: ProductionBatchStatus
    produced_quantity: int | None = Field(default=None, ge=0)
    waste_quantity: int | None = Field(default=None, ge=0)
    auto_complete_steps: bool = False
    notes: str | None = Field(default=None, max_length=1000)


class ProductionBatchOut(BaseModel):
    """Vue complète d'une fournée avec étapes et progression."""

    id: int
    batch_code: str
    production_date: date
    slot: ProductionSlot
    product_id: int
    product_name: str
    order_id: int | None
    assigned_user_id: int | None
    assigned_user_name: str | None
    planned_quantity: int
    produced_quantity: int
    waste_quantity: int
    priority: int
    status: ProductionBatchStatus
    progress_percent: float
    started_at: datetime | None
    completed_at: datetime | None
    notes: str | None
    created_at: datetime
    updated_at: datetime
    steps: list[ProductionStepOut]


class ProductionOperatorWorkloadOut(BaseModel):
    """Charge de production agrégée pour un opérateur sur une journée."""

    assigned_user_id: int | None
    operator_name: str
    batch_count: int
    planned_units: int
    produced_units: int
    completed_batches: int


class ProductionDailySummaryOut(BaseModel):
    """Synthèse journalière de charge, capacité et avancement atelier."""

    production_date: date
    has_capacity_limit: bool
    max_units: int | None
    max_batches: int | None
    total_batches: int
    planned_batches: int
    in_progress_batches: int
    completed_batches: int
    cancelled_batches: int
    planned_units: int
    produced_units: int
    waste_units: int
    remaining_units_capacity: int | None
    remaining_batches_capacity: int | None
    utilization_percent: float | None
    over_capacity: bool
    operator_workloads: list[ProductionOperatorWorkloadOut]


class GenerateBatchesFromOrdersRequest(BaseModel):
    """Paramètres de génération automatique des fournées depuis les commandes."""

    production_date: date
    slot: ProductionSlot = ProductionSlot.MORNING
    include_unscheduled_orders: bool = True
    assigned_user_id: int | None = None
    force_over_capacity: bool = False


class GenerateBatchesFromOrdersOut(BaseModel):
    """Résultat de la génération automatique des fournées."""

    production_date: date
    created_count: int
    skipped_products_count: int
    warnings: list[str]
    batches: list[ProductionBatchOut]

