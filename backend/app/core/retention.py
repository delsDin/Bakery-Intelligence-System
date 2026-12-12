"""Politique de conservation, archivage et purge contre l'accumulation des données.

Exécute les règles de rétention configurables sur les tables volumineuses
(événements comportementaux, notifications, prévisions historiques, sessions
assistant expirées, journaux d'audit anciens) et sur les preuves photo de
livraison, avec mode simulation (dry_run) et archivage JSONL optionnel.
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any, cast

from sqlalchemy import CursorResult, delete, func, select
from sqlalchemy.orm import Session

from app.core import storage_service
from app.core.config import settings
from app.models import (
    AssistantConversationMessage,
    AssistantPendingAction,
    AssistantSession,
    AuditLog,
    Notification,
    PendingActionStatus,
    SalesForecast,
    UserBehaviorEvent,
)


def _archive_audit_logs(logs: list[AuditLog], archive_dir: Path) -> str | None:
    """Archive une liste de journaux d'audit en JSONL avant suppression."""
    if not logs:
        return None
    archive_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    target = archive_dir / f"audit_logs_archive_{stamp}.jsonl"
    with target.open("w", encoding="utf-8") as fh:
        for row in logs:
            record = {
                "id": row.id,
                "user_id": row.user_id,
                "action": row.action,
                "entity_type": row.entity_type,
                "entity_id": row.entity_id,
                "details": row.details,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return str(target)


def _cleanup_expired_delivery_proofs(cutoff: datetime, dry_run: bool) -> int:
    """Supprime les fichiers de preuve photo de livraison plus anciens que la date limite."""
    candidate_dirs = [
        (storage_service._local_root(private=True) / "proofs").resolve(),
        (Path(settings.MEDIA_DIR).resolve() / "proofs").resolve(),
    ]
    seen_dirs: set[Path] = set()
    cutoff_ts = cutoff.timestamp()
    removed = 0
    for proofs_dir in candidate_dirs:
        if proofs_dir in seen_dirs or not proofs_dir.exists() or not proofs_dir.is_dir():
            continue
        seen_dirs.add(proofs_dir)
        for path in proofs_dir.iterdir():
            if not path.is_file() or not path.name.endswith(".webp"):
                continue
            if path.stat().st_mtime < cutoff_ts:
                removed += 1
                if not dry_run:
                    path.unlink(missing_ok=True)
    return removed


def run_data_retention_policy(
    db: Session,
    *,
    dry_run: bool = False,
    archive_audit_logs: bool = True,
    purge_audit_logs: bool = False,
) -> dict[str, Any]:
    """Applique la politique de conservation configurée et retourne le bilan détaillé.

    Args:
        db: Session SQLAlchemy active.
        dry_run: Si True, calcule uniquement les volumes éligibles sans supprimer.
        archive_audit_logs: Si True et purge_audit_logs=True, exporte en JSONL avant purge.
        purge_audit_logs: Active la suppression effective des journaux d'audit expirés.
    """
    now = datetime.now(timezone.utc)
    behavior_cutoff = now - timedelta(days=settings.RETENTION_BEHAVIOR_EVENTS_DAYS)
    notif_cutoff = now - timedelta(days=settings.RETENTION_NOTIFICATIONS_DAYS)
    forecast_cutoff = now - timedelta(days=settings.RETENTION_SALES_FORECASTS_DAYS)
    audit_cutoff = now - timedelta(days=settings.RETENTION_AUDIT_LOGS_DAYS)
    proof_cutoff = now - timedelta(days=settings.RETENTION_DELIVERY_PROOFS_DAYS)

    expired_sessions_cond = AssistantSession.expires_at < now
    expired_actions_cond = (
        (AssistantPendingAction.expires_at < now)
        & (AssistantPendingAction.status == PendingActionStatus.PENDING)
    )
    behavior_cond = UserBehaviorEvent.created_at < behavior_cutoff
    notif_cond = Notification.created_at < notif_cutoff
    conv_msg_cond = AssistantConversationMessage.created_at < notif_cutoff
    forecast_cond = SalesForecast.created_at < forecast_cutoff
    audit_cond = AuditLog.created_at < audit_cutoff

    if dry_run:
        counts = {
            "expired_assistant_sessions": int(
                db.scalar(select(func.count(AssistantSession.id)).where(expired_sessions_cond)) or 0
            ),
            "expired_assistant_actions": int(
                db.scalar(select(func.count(AssistantPendingAction.id)).where(expired_actions_cond)) or 0
            ),
            "behavior_events": int(
                db.scalar(select(func.count(UserBehaviorEvent.id)).where(behavior_cond)) or 0
            ),
            "notifications": int(
                db.scalar(select(func.count(Notification.id)).where(notif_cond)) or 0
            ),
            "conversation_messages": int(
                db.scalar(select(func.count(AssistantConversationMessage.id)).where(conv_msg_cond)) or 0
            ),
            "sales_forecasts": int(
                db.scalar(select(func.count(SalesForecast.id)).where(forecast_cond)) or 0
            ),
            "audit_logs_eligible": int(
                db.scalar(select(func.count(AuditLog.id)).where(audit_cond)) or 0
            ),
            "audit_logs_purged": 0,
            "delivery_proof_files": _cleanup_expired_delivery_proofs(proof_cutoff, dry_run=True),
        }
        return {
            "dry_run": True,
            "executed_at": now.isoformat(),
            "policy_days": {
                "behavior_events": settings.RETENTION_BEHAVIOR_EVENTS_DAYS,
                "notifications": settings.RETENTION_NOTIFICATIONS_DAYS,
                "sales_forecasts": settings.RETENTION_SALES_FORECASTS_DAYS,
                "audit_logs": settings.RETENTION_AUDIT_LOGS_DAYS,
                "delivery_proofs": settings.RETENTION_DELIVERY_PROOFS_DAYS,
            },
            "affected": counts,
            "audit_archive_path": None,
        }

    del_sessions = cast(
        CursorResult[Any],
        db.execute(delete(AssistantSession).where(expired_sessions_cond)),
    )
    del_actions = cast(
        CursorResult[Any],
        db.execute(delete(AssistantPendingAction).where(expired_actions_cond)),
    )
    del_behavior = cast(
        CursorResult[Any],
        db.execute(delete(UserBehaviorEvent).where(behavior_cond)),
    )
    del_notifs = cast(
        CursorResult[Any],
        db.execute(delete(Notification).where(notif_cond)),
    )
    del_conv_msgs = cast(
        CursorResult[Any],
        db.execute(delete(AssistantConversationMessage).where(conv_msg_cond)),
    )
    del_forecasts = cast(
        CursorResult[Any],
        db.execute(delete(SalesForecast).where(forecast_cond)),
    )

    audit_eligible_rows = list(db.scalars(select(AuditLog).where(audit_cond)).all())
    archive_path: str | None = None
    audit_purged = 0
    if purge_audit_logs and audit_eligible_rows:
        if archive_audit_logs:
            archive_path = _archive_audit_logs(audit_eligible_rows, Path(settings.RETENTION_ARCHIVE_DIR))
        del_audit = cast(CursorResult[Any], db.execute(delete(AuditLog).where(audit_cond)))
        audit_purged = int(del_audit.rowcount or 0)

    removed_proofs = _cleanup_expired_delivery_proofs(proof_cutoff, dry_run=False)
    db.commit()

    return {
        "dry_run": False,
        "executed_at": now.isoformat(),
        "policy_days": {
            "behavior_events": settings.RETENTION_BEHAVIOR_EVENTS_DAYS,
            "notifications": settings.RETENTION_NOTIFICATIONS_DAYS,
            "sales_forecasts": settings.RETENTION_SALES_FORECASTS_DAYS,
            "audit_logs": settings.RETENTION_AUDIT_LOGS_DAYS,
            "delivery_proofs": settings.RETENTION_DELIVERY_PROOFS_DAYS,
        },
        "affected": {
            "expired_assistant_sessions": int(del_sessions.rowcount or 0),
            "expired_assistant_actions": int(del_actions.rowcount or 0),
            "behavior_events": int(del_behavior.rowcount or 0),
            "notifications": int(del_notifs.rowcount or 0),
            "conversation_messages": int(del_conv_msgs.rowcount or 0),
            "sales_forecasts": int(del_forecasts.rowcount or 0),
            "audit_logs_eligible": len(audit_eligible_rows),
            "audit_logs_purged": audit_purged,
            "delivery_proof_files": removed_proofs,
        },
        "audit_archive_path": archive_path,
    }

