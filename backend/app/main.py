"""Point d'entrée principal du moteur modulaire FastAPI.

Initialise l'instance FastAPI, enregistre les modules métier et leurs
permissions, génère les métadonnées OpenAPI par module, configure les en-têtes
de sécurité HTTP, le cache statique média et le endpoint système (/health).
"""

from contextlib import asynccontextmanager
import secrets
import time

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.config import settings
from app.core.database import SessionLocal, engine, get_db
from app.core.logging import configure_logging
from app.core.modules import module_registry
from app.core.observability import capture_exception, init_error_tracking, operational_metrics
from app.models import Base, User
from app.modules import register_all_modules
from app.modules.catalog.service import get_media_root
from app.modules.core_auth.permissions import CORE_AUDIT_READ
from app.modules.deliveries.service import tracking_hub
from app.seed import seed_roles_and_admin

logger = configure_logging("DEBUG" if settings.DEBUG else "INFO")
init_error_tracking()
manifests = register_all_modules()


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Initialise les ressources applicatives au démarrage (tables dev, dossier média et synchro R2)."""
    get_media_root()
    try:
        from app.modules.assistants_whatsapp.assistant_router import sync_assistant_files_from_r2

        sync_assistant_files_from_r2()
    except Exception as exc:
        logger.warning("r2_assistant_files_sync_failed", extra={"error": type(exc).__name__})
    if settings.ENVIRONMENT == "development":
        Base.metadata.create_all(bind=engine)
        with SessionLocal() as db:
            seed_roles_and_admin(db)
    yield
    from app.modules.customers.notification_service import shutdown_notification_executor

    shutdown_notification_executor()


is_prod = settings.ENVIRONMENT.lower() == "production" and not settings.DEBUG

openapi_tags = [
    {"name": "Système", "description": "Sonde de santé et disponibilité de la base de données."},
    *module_registry.get_openapi_tags(),
]

app = FastAPI(
    title=settings.APP_NAME,
    version="1.0.0",
    description=(
        "Moteur backend modulaire de gestion et de vente pour atelier de pâtisserie. "
        "Chaque module métier peut être activé ou désactivé selon les besoins de l'atelier."
    ),
    openapi_tags=openapi_tags,
    docs_url=None if is_prod else "/docs",
    redoc_url=None if is_prod else "/redoc",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Total-Count"],
)


@app.middleware("http")
async def security_headers_and_access_log(request: Request, call_next):
    """Ajoute les en-têtes de sécurité HTTP, le cache média et journalise chaque requête en JSON."""
    request_id = request.headers.get("X-Request-ID") or secrets.token_hex(8)
    request.state.request_id = request_id
    start = time.perf_counter()
    response = await call_next(request)
    duration_ms = round((time.perf_counter() - start) * 1000, 2)

    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    media_prefix = settings.MEDIA_URL_PREFIX.rstrip("/") + "/"
    if request.url.path.startswith(media_prefix) and response.status_code == 200:
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    if settings.ENVIRONMENT.lower() == "production":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

    operational_metrics.record_request(
        status_code=response.status_code,
        duration_ms=duration_ms,
        path=request.url.path,
    )
    logger.info(
        "http_request",
        extra={
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "duration_ms": duration_ms,
            "client_ip": request.client.host if request.client else "unknown",
        },
    )
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Capture toute erreur non gérée pour la journaliser en JSON sans exposer de trace."""
    request_id = getattr(request.state, "request_id", "unknown")
    operational_metrics.record_request(status_code=500, duration_ms=0.0, path=request.url.path)
    capture_exception(
        exc,
        context={
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
        },
    )
    logger.exception(
        "unhandled_exception",
        exc_info=exc,
        extra={
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status_code": 500,
        },
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Erreur interne du serveur", "request_id": request_id},
    )


class _PublicMediaStaticFiles(StaticFiles):
    """Sert uniquement les médias publics et bloque explicitement tout préfixe privé (ex. anciens proofs/)."""

    _PRIVATE_PREFIXES = ("proofs", "custom_orders", "whatsapp_inbox", "invoices")

    async def get_response(self, path: str, scope):
        normalized = path.replace("\\", "/").strip().lstrip("/").lower()
        first_segment = normalized.split("/", 1)[0] if normalized else ""
        if first_segment in self._PRIVATE_PREFIXES:
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"detail": "Accès interdit aux médias privés via le montage public."},
            )
        return await super().get_response(path, scope)


# Montage du dossier statique pour servir les images WebP publiques uniquement
app.mount(
    settings.MEDIA_URL_PREFIX,
    _PublicMediaStaticFiles(directory=str(get_media_root())),
    name="media",
)


class HealthCheckOut(BaseModel):
    """État de disponibilité de l'API et de la base de données."""

    status: str
    database: str
    environment: str


class OperationalMetricsOut(BaseModel):
    """Métriques opérationnelles légères destinées à la supervision."""

    uptime_seconds: float
    environment: str
    sentry_enabled: bool
    http_requests_total: int
    http_2xx_total: int
    http_4xx_total: int
    http_5xx_total: int
    error_rate_5xx_pct: float
    avg_latency_ms: float
    last_5xx_at: str | None = None
    last_5xx_path: str | None = None
    active_websocket_connections: int
    media_files_count: int
    media_disk_used_bytes: int
    media_disk_free_bytes: int
    last_retention_run_at: str | None = None


@app.get("/health", tags=["Système"], response_model=HealthCheckOut)
def health_check(db: Session = Depends(get_db)):
    """Vérifie la disponibilité de l'API et de la connexion à la base de données."""
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Base de données inaccessible",
        ) from exc
    return {"status": "ok", "database": "connected", "environment": settings.ENVIRONMENT}


@app.get("/api/system/metrics", tags=["Système"], response_model=OperationalMetricsOut)
def get_operational_metrics(
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CORE_AUDIT_READ)),
):
    """Retourne les métriques opérationnelles (trafic, taux 5xx, disque média, WS, rétention)."""
    return operational_metrics.snapshot(
        db=db,
        media_dir=get_media_root(),
        active_ws_connections=tracking_hub.active_connections_count(),
    )


for _manifest in manifests:
    for _router in _manifest.routers:
        app.include_router(_router)
