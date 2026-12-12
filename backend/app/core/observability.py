"""Observabilité opérationnelle et intégration optionnelle du suivi d'erreurs.

Fournit un collecteur léger de métriques HTTP/disque/WebSocket en mémoire ainsi
qu'une passerelle optionnelle vers Sentry (activée uniquement lorsque SENTRY_DSN
est configuré, avec send_default_pii=False par défaut).
"""

from datetime import datetime, timezone
import importlib
import logging
from pathlib import Path
import shutil
import threading
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import AuditLog

logger = logging.getLogger("bakery_api")

_sentry_module: Any = None


def init_error_tracking() -> bool:
    """Initialise Sentry si SENTRY_DSN est configuré et le SDK disponible."""
    global _sentry_module
    dsn = settings.SENTRY_DSN.strip()
    if not dsn:
        _sentry_module = None
        return False
    try:
        sdk = importlib.import_module("sentry_sdk")
    except ImportError:
        logger.warning(
            "sentry_sdk_missing",
            extra={"detail": "SENTRY_DSN est défini mais le paquet sentry-sdk n'est pas installé"},
        )
        _sentry_module = None
        return False

    sdk.init(
        dsn=dsn,
        environment=settings.ENVIRONMENT,
        traces_sample_rate=settings.SENTRY_TRACES_SAMPLE_RATE,
        send_default_pii=False,
    )
    _sentry_module = sdk
    logger.info("sentry_initialized", extra={"environment": settings.ENVIRONMENT})
    return True


def is_error_tracking_active() -> bool:
    """Indique si le suivi d'erreurs externe est initialisé."""
    return _sentry_module is not None


def capture_exception(exc: Exception, context: dict[str, Any] | None = None) -> None:
    """Transmet une exception non gérée au suivi d'erreurs externe s'il est actif."""
    if _sentry_module is None:
        return
    try:
        if context and hasattr(_sentry_module, "push_scope"):
            with _sentry_module.push_scope() as scope:
                for key, value in context.items():
                    scope.set_extra(key, value)
                _sentry_module.capture_exception(exc)
        else:
            _sentry_module.capture_exception(exc)
    except Exception:
        logger.warning("sentry_capture_failed")


class OperationalMetrics:
    """Compteurs opérationnels légers et thread-safe pour la supervision."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        """Réinitialise les compteurs (utile pour les tests unitaires)."""
        with self._lock:
            self._started_at = time.monotonic()
            self._requests_total = 0
            self._2xx_total = 0
            self._4xx_total = 0
            self._5xx_total = 0
            self._latency_sum_ms = 0.0
            self._last_5xx_at: str | None = None
            self._last_5xx_path: str | None = None

    def record_request(self, status_code: int, duration_ms: float, path: str) -> None:
        """Enregistre le résultat et la latence d'une requête HTTP."""
        with self._lock:
            self._requests_total += 1
            self._latency_sum_ms += max(0.0, duration_ms)
            if 200 <= status_code < 400:
                self._2xx_total += 1
            elif 400 <= status_code < 500:
                self._4xx_total += 1
            elif status_code >= 500:
                self._5xx_total += 1
                self._last_5xx_at = datetime.now(timezone.utc).isoformat()
                self._last_5xx_path = path

    def snapshot(
        self,
        *,
        db: Session,
        media_dir: Path,
        active_ws_connections: int,
    ) -> dict[str, Any]:
        """Construit un instantané JSON des métriques opérationnelles."""
        with self._lock:
            uptime = round(max(0.0, time.monotonic() - self._started_at), 2)
            total = self._requests_total
            ok_total = self._2xx_total
            err_4xx = self._4xx_total
            err_5xx = self._5xx_total
            avg_ms = round(self._latency_sum_ms / total, 2) if total > 0 else 0.0
            err_rate = round((err_5xx / total) * 100.0, 2) if total > 0 else 0.0
            last_5xx_at = self._last_5xx_at
            last_5xx_path = self._last_5xx_path

        media_files_count = 0
        media_used_bytes = 0
        if media_dir.exists():
            for entry in media_dir.rglob("*"):
                if entry.is_file():
                    media_files_count += 1
                    try:
                        media_used_bytes += entry.stat().st_size
                    except OSError:
                        continue
        disk_target = media_dir if media_dir.exists() else Path(".")
        disk_free_bytes = shutil.disk_usage(disk_target).free

        last_retention_log = db.scalar(
            select(AuditLog.created_at)
            .where(AuditLog.action == "data_retention_run")
            .order_by(AuditLog.created_at.desc())
            .limit(1)
        )

        return {
            "uptime_seconds": uptime,
            "environment": settings.ENVIRONMENT,
            "sentry_enabled": is_error_tracking_active(),
            "http_requests_total": total,
            "http_2xx_total": ok_total,
            "http_4xx_total": err_4xx,
            "http_5xx_total": err_5xx,
            "error_rate_5xx_pct": err_rate,
            "avg_latency_ms": avg_ms,
            "last_5xx_at": last_5xx_at,
            "last_5xx_path": last_5xx_path,
            "active_websocket_connections": active_ws_connections,
            "media_files_count": media_files_count,
            "media_disk_used_bytes": media_used_bytes,
            "media_disk_free_bytes": disk_free_bytes,
            "last_retention_run_at": last_retention_log.isoformat() if last_retention_log is not None else None,
        }


operational_metrics = OperationalMetrics()

