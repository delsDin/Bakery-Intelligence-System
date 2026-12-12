"""Service métier du planning de fabrication atelier.

Ce module gère les capacités journalières, la création et la planification des
fournées, le contrôle de charge, l'affectation des opérateurs de production,
le suivi d'avancement étape par étape et la génération depuis les commandes.
"""

from collections import defaultdict
from datetime import date, datetime, timezone
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AuditLog,
    Order,
    OrderStatus,
    Product,
    ProductionBatch,
    ProductionBatchStatus,
    ProductionDailyCapacity,
    ProductionSlot,
    ProductionStep,
    ProductionStepStatus,
    User,
)
from app.modules.production_inventory.planning_schemas import (
    GenerateBatchesFromOrdersOut,
    GenerateBatchesFromOrdersRequest,
    ProductionBatchCreate,
    ProductionBatchOut,
    ProductionBatchStatusUpdate,
    ProductionBatchUpdate,
    ProductionDailyCapacityUpsert,
    ProductionDailySummaryOut,
    ProductionOperatorWorkloadOut,
    ProductionStepOut,
    ProductionStepUpdate,
)

DEFAULT_STEP_TEMPLATES: tuple[tuple[str, int], ...] = (
    ("Pesée et préparation", 20),
    ("Façonnage et pousse", 45),
    ("Cuisson", 35),
    ("Finition et contrôle qualité", 20),
)

ALLOWED_BATCH_TRANSITIONS: dict[ProductionBatchStatus, set[ProductionBatchStatus]] = {
    ProductionBatchStatus.PLANNED: {ProductionBatchStatus.IN_PROGRESS, ProductionBatchStatus.CANCELLED},
    ProductionBatchStatus.IN_PROGRESS: {ProductionBatchStatus.COMPLETED, ProductionBatchStatus.CANCELLED},
    ProductionBatchStatus.COMPLETED: set(),
    ProductionBatchStatus.CANCELLED: set(),
}


def _now_utc() -> datetime:
    """Retourne l'horodatage UTC courant."""
    return datetime.now(timezone.utc)


def _generate_batch_code(production_date: date) -> str:
    """Génère un code unique lisible pour une fournée atelier."""
    suffix = uuid.uuid4().hex[:6].upper()
    return f"LOT-{production_date.strftime('%Y%m%d')}-{suffix}"


def _is_admin(user: User) -> bool:
    """Indique si l'utilisateur dispose du rôle admin."""
    return "admin" in {role.code for role in user.roles}


def _validate_operator(db: Session, assigned_user_id: int | None) -> User | None:
    """Valide qu'un opérateur affecté est actif et habilité à la production."""
    if assigned_user_id is None:
        return None
    operator = db.get(User, assigned_user_id)
    if operator is None or not operator.is_active:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Opérateur de production introuvable ou inactif",
        )
    role_codes = {role.code for role in operator.roles}
    if not (role_codes & {"production", "admin"}):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="L'utilisateur affecté doit posséder le rôle production ou admin",
        )
    return operator


def _enforce_daily_capacity(
    db: Session,
    production_date: date,
    additional_units: int,
    additional_batches: int,
    *,
    exclude_batch_id: int | None = None,
    force_over_capacity: bool = False,
    actor: User,
) -> None:
    """Vérifie le respect de la capacité journalière avant planification."""
    capacity = db.scalar(
        select(ProductionDailyCapacity)
        .where(ProductionDailyCapacity.production_date == production_date)
        .with_for_update()
    )
    if capacity is None:
        return

    query = select(ProductionBatch).where(
        ProductionBatch.production_date == production_date,
        ProductionBatch.status != ProductionBatchStatus.CANCELLED,
    )
    if exclude_batch_id is not None:
        query = query.where(ProductionBatch.id != exclude_batch_id)
    active_batches = list(db.scalars(query).all())

    projected_units = sum(batch.planned_quantity for batch in active_batches) + additional_units
    projected_batches = len(active_batches) + additional_batches

    exceeds_units = projected_units > capacity.max_units
    exceeds_batches = projected_batches > capacity.max_batches
    if not (exceeds_units or exceeds_batches):
        return

    if force_over_capacity:
        if not _is_admin(actor):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Seul un administrateur peut forcer un dépassement de capacité journalière",
            )
        return

    details: list[str] = []
    if exceeds_units:
        details.append(f"unités planifiées ({projected_units}) > capacité ({capacity.max_units})")
    if exceeds_batches:
        details.append(f"fournées ({projected_batches}) > capacité ({capacity.max_batches})")
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"Capacité journalière dépassée pour le {production_date.isoformat()} : {', '.join(details)}",
    )


def _compute_progress_percent(batch: ProductionBatch) -> float:
    """Calcule le pourcentage d'avancement d'une fournée selon ses étapes."""
    if batch.status == ProductionBatchStatus.COMPLETED:
        return 100.0
    if not batch.steps:
        return 0.0
    finished = sum(
        1
        for step in batch.steps
        if step.status in {ProductionStepStatus.DONE, ProductionStepStatus.SKIPPED}
    )
    return round((finished / len(batch.steps)) * 100.0, 2)


def serialize_batch(batch: ProductionBatch) -> ProductionBatchOut:
    """Sérialise une fournée et ses étapes ordonnées pour l'API."""
    ordered_steps = sorted(batch.steps, key=lambda item: item.step_order)
    return ProductionBatchOut(
        id=batch.id,
        batch_code=batch.batch_code,
        production_date=batch.production_date,
        slot=batch.slot,
        product_id=batch.product_id,
        product_name=batch.product.name if batch.product is not None else "",
        order_id=batch.order_id,
        assigned_user_id=batch.assigned_user_id,
        assigned_user_name=batch.assigned_user.full_name if batch.assigned_user is not None else None,
        planned_quantity=batch.planned_quantity,
        produced_quantity=batch.produced_quantity,
        waste_quantity=batch.waste_quantity,
        priority=batch.priority,
        status=batch.status,
        progress_percent=_compute_progress_percent(batch),
        started_at=batch.started_at,
        completed_at=batch.completed_at,
        notes=batch.notes,
        created_at=batch.created_at,
        updated_at=batch.updated_at,
        steps=[
            ProductionStepOut(
                id=step.id,
                batch_id=step.batch_id,
                step_order=step.step_order,
                title=step.title,
                assigned_user_id=step.assigned_user_id,
                assigned_user_name=step.assigned_user.full_name if step.assigned_user is not None else None,
                status=step.status,
                estimated_minutes=step.estimated_minutes,
                started_at=step.started_at,
                completed_at=step.completed_at,
                notes=step.notes,
            )
            for step in ordered_steps
        ],
    )


def upsert_daily_capacity(
    db: Session,
    production_date: date,
    payload: ProductionDailyCapacityUpsert,
    actor: User,
) -> ProductionDailyCapacity:
    """Crée ou met à jour la capacité journalière d'une date de production."""
    capacity = db.scalar(
        select(ProductionDailyCapacity)
        .where(ProductionDailyCapacity.production_date == production_date)
        .with_for_update()
    )
    if capacity is None:
        capacity = ProductionDailyCapacity(
            production_date=production_date,
            max_units=payload.max_units,
            max_batches=payload.max_batches,
            notes=payload.notes,
        )
        db.add(capacity)
    else:
        capacity.max_units = payload.max_units
        capacity.max_batches = payload.max_batches
        capacity.notes = payload.notes

    db.flush()
    db.add(
        AuditLog(
            user_id=actor.id,
            action="production_capacity_upserted",
            entity_type="production_daily_capacity",
            entity_id=str(capacity.id),
            details=f"date={production_date.isoformat()}, max_units={capacity.max_units}, max_batches={capacity.max_batches}",
        )
    )
    db.commit()
    db.refresh(capacity)
    return capacity


def create_production_batch(
    db: Session,
    payload: ProductionBatchCreate,
    actor: User,
) -> ProductionBatch:
    """Crée une fournée atelier avec validation produit, opérateur et capacité."""
    product = db.get(Product, payload.product_id)
    if product is None or not product.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable ou inactif")

    if payload.order_id is not None:
        order = db.get(Order, payload.order_id)
        if order is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Commande associée introuvable")

    _validate_operator(db, payload.assigned_user_id)
    _enforce_daily_capacity(
        db,
        payload.production_date,
        additional_units=payload.planned_quantity,
        additional_batches=1,
        force_over_capacity=payload.force_over_capacity,
        actor=actor,
    )

    batch = ProductionBatch(
        batch_code=_generate_batch_code(payload.production_date),
        production_date=payload.production_date,
        slot=payload.slot,
        product_id=payload.product_id,
        order_id=payload.order_id,
        assigned_user_id=payload.assigned_user_id,
        planned_quantity=payload.planned_quantity,
        priority=payload.priority,
        status=ProductionBatchStatus.PLANNED,
        notes=payload.notes,
    )

    if payload.steps:
        for index, step_in in enumerate(payload.steps, start=1):
            _validate_operator(db, step_in.assigned_user_id)
            batch.steps.append(
                ProductionStep(
                    step_order=index,
                    title=step_in.title,
                    assigned_user_id=step_in.assigned_user_id or payload.assigned_user_id,
                    estimated_minutes=step_in.estimated_minutes,
                    notes=step_in.notes,
                )
            )
    else:
        for index, (title, minutes) in enumerate(DEFAULT_STEP_TEMPLATES, start=1):
            batch.steps.append(
                ProductionStep(
                    step_order=index,
                    title=title,
                    assigned_user_id=payload.assigned_user_id,
                    estimated_minutes=minutes,
                )
            )

    db.add(batch)
    db.flush()
    db.add(
        AuditLog(
            user_id=actor.id,
            action="production_batch_created",
            entity_type="production_batch",
            entity_id=str(batch.id),
            details=(
                f"code={batch.batch_code}, product_id={batch.product_id}, "
                f"qty={batch.planned_quantity}, date={batch.production_date.isoformat()}"
            ),
        )
    )
    db.commit()
    db.refresh(batch)
    return batch


def update_production_batch(
    db: Session,
    batch_id: int,
    payload: ProductionBatchUpdate,
    actor: User,
) -> ProductionBatch:
    """Met à jour les paramètres d'une fournée non terminée."""
    batch = db.scalar(select(ProductionBatch).where(ProductionBatch.id == batch_id).with_for_update())
    if batch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fournée introuvable")
    if batch.status in {ProductionBatchStatus.COMPLETED, ProductionBatchStatus.CANCELLED}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible de modifier une fournée terminée ou annulée",
        )

    data = payload.model_dump(exclude_unset=True)
    force_over_capacity = bool(data.pop("force_over_capacity", False))

    if "assigned_user_id" in data:
        _validate_operator(db, data["assigned_user_id"])

    target_date = data.get("production_date", batch.production_date)
    target_quantity = data.get("planned_quantity", batch.planned_quantity)
    if target_date != batch.production_date or target_quantity != batch.planned_quantity:
        _enforce_daily_capacity(
            db,
            target_date,
            additional_units=target_quantity,
            additional_batches=1,
            exclude_batch_id=batch.id,
            force_over_capacity=force_over_capacity,
            actor=actor,
        )

    for field, value in data.items():
        setattr(batch, field, value)

    db.add(
        AuditLog(
            user_id=actor.id,
            action="production_batch_updated",
            entity_type="production_batch",
            entity_id=str(batch.id),
            details=f"fields={sorted(data.keys())}",
        )
    )
    db.commit()
    db.refresh(batch)
    return batch


def transition_production_batch_status(
    db: Session,
    batch_id: int,
    payload: ProductionBatchStatusUpdate,
    actor: User,
) -> ProductionBatch:
    """Applique une transition d'état validée sur une fournée."""
    batch = db.scalar(select(ProductionBatch).where(ProductionBatch.id == batch_id).with_for_update())
    if batch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fournée introuvable")

    if payload.status == batch.status:
        return batch

    allowed = ALLOWED_BATCH_TRANSITIONS.get(batch.status, set())
    if payload.status not in allowed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Transition de fournée interdite : {batch.status.value} -> {payload.status.value}",
        )

    now = _now_utc()
    if payload.status == ProductionBatchStatus.IN_PROGRESS:
        batch.started_at = batch.started_at or now
    elif payload.status == ProductionBatchStatus.COMPLETED:
        incomplete_steps = [
            step
            for step in batch.steps
            if step.status not in {ProductionStepStatus.DONE, ProductionStepStatus.SKIPPED}
        ]
        if incomplete_steps:
            if not payload.auto_complete_steps:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Toutes les étapes doivent être terminées ou ignorées avant de clôturer la fournée",
                )
            for step in incomplete_steps:
                step.status = ProductionStepStatus.DONE
                step.started_at = step.started_at or now
                step.completed_at = now
        batch.started_at = batch.started_at or now
        batch.completed_at = now
        batch.produced_quantity = (
            payload.produced_quantity if payload.produced_quantity is not None else batch.planned_quantity
        )
        if payload.waste_quantity is not None:
            batch.waste_quantity = payload.waste_quantity

    batch.status = payload.status
    if payload.notes is not None:
        batch.notes = payload.notes

    db.add(
        AuditLog(
            user_id=actor.id,
            action="production_batch_status_changed",
            entity_type="production_batch",
            entity_id=str(batch.id),
            details=(
                f"status={batch.status.value}, produced={batch.produced_quantity}, waste={batch.waste_quantity}"
            ),
        )
    )
    db.commit()
    db.refresh(batch)
    return batch


def update_production_step(
    db: Session,
    batch_id: int,
    step_id: int,
    payload: ProductionStepUpdate,
    actor: User,
) -> ProductionBatch:
    """Met à jour l'avancement ou l'opérateur d'une étape de fabrication."""
    batch = db.scalar(select(ProductionBatch).where(ProductionBatch.id == batch_id).with_for_update())
    if batch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fournée introuvable")
    if batch.status in {ProductionBatchStatus.COMPLETED, ProductionBatchStatus.CANCELLED}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Impossible de modifier une étape sur une fournée terminée ou annulée",
        )

    step = next((item for item in batch.steps if item.id == step_id), None)
    if step is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Étape introuvable dans cette fournée")

    data = payload.model_dump(exclude_unset=True)
    if "assigned_user_id" in data:
        _validate_operator(db, data["assigned_user_id"])
        step.assigned_user_id = data["assigned_user_id"]
    if "estimated_minutes" in data:
        step.estimated_minutes = data["estimated_minutes"]
    if "notes" in data:
        step.notes = data["notes"]

    if "status" in data and data["status"] is not None:
        new_status: ProductionStepStatus = data["status"]
        now = _now_utc()
        step.status = new_status
        if new_status == ProductionStepStatus.IN_PROGRESS:
            step.started_at = step.started_at or now
            if batch.status == ProductionBatchStatus.PLANNED:
                batch.status = ProductionBatchStatus.IN_PROGRESS
                batch.started_at = batch.started_at or now
        elif new_status == ProductionStepStatus.DONE:
            step.started_at = step.started_at or now
            step.completed_at = now
            if batch.status == ProductionBatchStatus.PLANNED:
                batch.status = ProductionBatchStatus.IN_PROGRESS
                batch.started_at = batch.started_at or now
        elif new_status == ProductionStepStatus.TODO:
            step.completed_at = None

    db.add(
        AuditLog(
            user_id=actor.id,
            action="production_step_updated",
            entity_type="production_step",
            entity_id=str(step.id),
            details=f"batch_id={batch.id}, status={step.status.value}, assigned_user_id={step.assigned_user_id}",
        )
    )
    db.commit()
    db.refresh(batch)
    return batch


def compute_daily_summary(db: Session, production_date: date) -> ProductionDailySummaryOut:
    """Calcule la synthèse journalière de charge, capacité et répartition par opérateur."""
    capacity = db.scalar(
        select(ProductionDailyCapacity).where(ProductionDailyCapacity.production_date == production_date)
    )
    batches = list(
        db.scalars(
            select(ProductionBatch)
            .where(ProductionBatch.production_date == production_date)
            .order_by(ProductionBatch.priority.asc(), ProductionBatch.id.asc())
        ).all()
    )

    active_batches = [batch for batch in batches if batch.status != ProductionBatchStatus.CANCELLED]
    planned_batches = sum(1 for batch in batches if batch.status == ProductionBatchStatus.PLANNED)
    in_progress_batches = sum(1 for batch in batches if batch.status == ProductionBatchStatus.IN_PROGRESS)
    completed_batches = sum(1 for batch in batches if batch.status == ProductionBatchStatus.COMPLETED)
    cancelled_batches = sum(1 for batch in batches if batch.status == ProductionBatchStatus.CANCELLED)

    planned_units = sum(batch.planned_quantity for batch in active_batches)
    produced_units = sum(batch.produced_quantity for batch in active_batches)
    waste_units = sum(batch.waste_quantity for batch in active_batches)

    max_units = capacity.max_units if capacity is not None else None
    max_batches = capacity.max_batches if capacity is not None else None
    remaining_units = (max_units - planned_units) if max_units is not None else None
    remaining_batches = (max_batches - len(active_batches)) if max_batches is not None else None
    utilization = round((planned_units / max_units) * 100.0, 2) if max_units else None
    over_capacity = bool(
        (max_units is not None and planned_units > max_units)
        or (max_batches is not None and len(active_batches) > max_batches)
    )

    grouped: dict[int | None, dict[str, int | str | None]] = {}
    for batch in active_batches:
        key = batch.assigned_user_id
        if key not in grouped:
            grouped[key] = {
                "assigned_user_id": key,
                "operator_name": batch.assigned_user.full_name if batch.assigned_user is not None else "Non affecté",
                "batch_count": 0,
                "planned_units": 0,
                "produced_units": 0,
                "completed_batches": 0,
            }
        bucket = grouped[key]
        bucket["batch_count"] = int(bucket["batch_count"] or 0) + 1
        bucket["planned_units"] = int(bucket["planned_units"] or 0) + batch.planned_quantity
        bucket["produced_units"] = int(bucket["produced_units"] or 0) + batch.produced_quantity
        if batch.status == ProductionBatchStatus.COMPLETED:
            bucket["completed_batches"] = int(bucket["completed_batches"] or 0) + 1

    workloads = [
        ProductionOperatorWorkloadOut(
            assigned_user_id=entry["assigned_user_id"] if isinstance(entry["assigned_user_id"], int) else None,
            operator_name=str(entry["operator_name"]),
            batch_count=int(entry["batch_count"] or 0),
            planned_units=int(entry["planned_units"] or 0),
            produced_units=int(entry["produced_units"] or 0),
            completed_batches=int(entry["completed_batches"] or 0),
        )
        for entry in sorted(grouped.values(), key=lambda item: (-int(item["planned_units"] or 0), str(item["operator_name"])))
    ]

    return ProductionDailySummaryOut(
        production_date=production_date,
        has_capacity_limit=capacity is not None,
        max_units=max_units,
        max_batches=max_batches,
        total_batches=len(active_batches),
        planned_batches=planned_batches,
        in_progress_batches=in_progress_batches,
        completed_batches=completed_batches,
        cancelled_batches=cancelled_batches,
        planned_units=planned_units,
        produced_units=produced_units,
        waste_units=waste_units,
        remaining_units_capacity=remaining_units,
        remaining_batches_capacity=remaining_batches,
        utilization_percent=utilization,
        over_capacity=over_capacity,
        operator_workloads=workloads,
    )


def generate_batches_from_orders(
    db: Session,
    payload: GenerateBatchesFromOrdersRequest,
    actor: User,
) -> GenerateBatchesFromOrdersOut:
    """Génère les fournées manquantes à partir des commandes confirmées ou en préparation."""
    _validate_operator(db, payload.assigned_user_id)

    active_orders = list(
        db.scalars(
            select(Order).where(
                Order.status.in_([OrderStatus.CONFIRMED, OrderStatus.IN_PREPARATION])
            )
        ).all()
    )

    demanded_by_product: dict[int, int] = defaultdict(int)
    for order in active_orders:
        order_target_date = order.requested_datetime.date() if order.requested_datetime is not None else None
        if order_target_date == payload.production_date or (
            order_target_date is None and payload.include_unscheduled_orders
        ):
            for item in order.items:
                if item.product_id is not None:
                    demanded_by_product[item.product_id] += item.quantity

    existing_batches = list(
        db.scalars(
            select(ProductionBatch).where(
                ProductionBatch.production_date == payload.production_date,
                ProductionBatch.status != ProductionBatchStatus.CANCELLED,
            )
        ).all()
    )
    already_planned: dict[int, int] = defaultdict(int)
    for batch in existing_batches:
        already_planned[batch.product_id] += batch.planned_quantity

    created: list[ProductionBatch] = []
    skipped = 0
    warnings: list[str] = []

    for product_id, needed_qty in sorted(demanded_by_product.items()):
        remaining_qty = needed_qty - already_planned.get(product_id, 0)
        if remaining_qty <= 0:
            skipped += 1
            continue
        try:
            batch = create_production_batch(
                db,
                ProductionBatchCreate(
                    production_date=payload.production_date,
                    slot=payload.slot,
                    product_id=product_id,
                    assigned_user_id=payload.assigned_user_id,
                    planned_quantity=remaining_qty,
                    priority=2,
                    notes=f"Générée depuis les commandes actives du {payload.production_date.isoformat()}",
                    force_over_capacity=payload.force_over_capacity,
                ),
                actor=actor,
            )
            created.append(batch)
        except HTTPException as exc:
            if exc.status_code == status.HTTP_409_CONFLICT:
                warnings.append(f"Produit {product_id} (quantité {remaining_qty}) non planifié : {exc.detail}")
            else:
                raise

    return GenerateBatchesFromOrdersOut(
        production_date=payload.production_date,
        created_count=len(created),
        skipped_products_count=skipped,
        warnings=warnings,
        batches=[serialize_batch(batch) for batch in created],
    )
