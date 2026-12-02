"""Point d'entrée principal de l'application FastAPI.

Initialise l'instance FastAPI, configure la journalisation JSON, les en-têtes
de sécurité HTTP, le middleware CORS, le répertoire des médias statiques,
l'ensemble des routeurs REST et le endpoint système de santé (/health).
"""

from contextlib import asynccontextmanager
import secrets
import time

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.routers import (
    analytics,
    assistant,
    audit,
    auth,
    catalog,
    customers,
    deliveries,
    engagement,
    expenses,
    inventory,
    media,
    notifications,
    orders,
    payments,
    procurement,
    promotions,
    recipes,
    referrals,
    settings as shop_settings_router,
    tracking,
    users,
    whatsapp,
)
from app.core.config import settings
from app.core.database import SessionLocal, engine, get_db
from app.core.logging import configure_logging
from app.models import Base
from app.seed import seed_roles_and_admin
from app.services.media_service import get_media_root

logger = configure_logging("DEBUG" if settings.DEBUG else "INFO")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Initialise les ressources applicatives au démarrage (tables dev et dossier média)."""
    get_media_root()
    if settings.ENVIRONMENT == "development":
        Base.metadata.create_all(bind=engine)
        with SessionLocal() as db:
            seed_roles_and_admin(db)
    yield


is_prod = settings.ENVIRONMENT.lower() == "production" and not settings.DEBUG

app = FastAPI(
    title=settings.APP_NAME,
    version="0.3.0",
    description="API REST de gestion et de vente pour atelier de pâtisserie",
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
)


@app.middleware("http")
async def security_headers_and_access_log(request: Request, call_next):
    """Ajoute les en-têtes de sécurité HTTP et journalise chaque requête en JSON."""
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


# Montage du dossier statique pour servir les images WebP compressées
app.mount(
    settings.MEDIA_URL_PREFIX,
    StaticFiles(directory=str(get_media_root())),
    name="media",
)


@app.get("/health", tags=["Système"])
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


app.include_router(auth.router)
app.include_router(users.router)
app.include_router(customers.router)
app.include_router(catalog.router)
app.include_router(recipes.router)
app.include_router(orders.router)
app.include_router(payments.router)
app.include_router(promotions.router)
app.include_router(inventory.router)
app.include_router(deliveries.router)
app.include_router(expenses.router)
app.include_router(analytics.router)
app.include_router(assistant.router)
app.include_router(notifications.router)
app.include_router(audit.router)
app.include_router(media.router)
app.include_router(procurement.router)
app.include_router(engagement.router)
app.include_router(referrals.router)
app.include_router(shop_settings_router.router)
app.include_router(tracking.router)
app.include_router(whatsapp.router)
