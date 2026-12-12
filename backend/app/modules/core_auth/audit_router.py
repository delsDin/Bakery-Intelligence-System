from datetime import datetime
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.database import get_db
from app.core.retention import run_data_retention_policy
from app.models import AuditLog, User
from app.modules.core_auth.permissions import CORE_AUDIT_READ, CORE_RETENTION_RUN

router = APIRouter(prefix="/api/audit-logs", tags=["Journal d'audit"])


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    user_id: int | None
    action: str
    entity_type: str
    entity_id: str | None
    details: str | None
    created_at: datetime


@router.get("", response_model=list[AuditLogOut])
def list_audit_logs(
    entity_type: str | None = None,
    action: str | None = None,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CORE_AUDIT_READ)),
):
    stmt = select(AuditLog)
    if entity_type:
        stmt = stmt.where(AuditLog.entity_type == entity_type)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    stmt = stmt.order_by(AuditLog.id.desc()).offset(skip).limit(limit)
    return list(db.scalars(stmt).all())


class RetentionReportOut(BaseModel):
    """Bilan structuré d'une simulation ou exécution de la politique de conservation."""

    dry_run: bool
    executed_at: str
    policy_days: dict[str, int]
    affected: dict[str, int]
    audit_archive_path: str | None = None


@router.post("/retention/run", response_model=RetentionReportOut)
def execute_retention_policy(
    dry_run: bool = Query(default=True, description="Simulation sans suppression si True"),
    purge_audit_logs: bool = Query(default=False, description="Purge avec archivage JSONL des anciens logs d'audit"),
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CORE_RETENTION_RUN)),
):
    """Exécute ou simule la politique de conservation et purge des données anciennes."""
    report = run_data_retention_policy(
        db=db,
        dry_run=dry_run,
        archive_audit_logs=True,
        purge_audit_logs=purge_audit_logs,
    )
    if not dry_run:
        db.add(
            AuditLog(
                user_id=admin.id,
                action="run_data_retention",
                entity_type="system",
                entity_id="retention_policy",
                details=str(report["affected"]),
            )
        )
        db.commit()
    return report

