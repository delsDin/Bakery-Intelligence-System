"""Point d'entrée principal de l'application FastAPI.

Ce module initialise l'instance FastAPI, configure le middleware CORS, monte le
répertoire des médias statiques, enregistre l'ensemble des routeurs REST et
expose le endpoint système de santé (/health).
"""

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.routers import (
    analytics,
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
    settings as shop_settings_router,
    users,
)
from app.core.config import settings
from app.core.database import SessionLocal, engine, get_db
from app.models import Base
from app.seed import seed_roles_and_admin
from app.services.media_service import get_media_root


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Initialise les ressources applicatives au démarrage (tables dev et dossier média)."""
    get_media_root()
    if settings.ENVIRONMENT == "development":
        Base.metadata.create_all(bind=engine)
        with SessionLocal() as db:
            seed_roles_and_admin(db)
    yield


app = FastAPI(
    title=settings.APP_NAME,
    version="0.3.0",
    description="API REST de gestion et de vente pour atelier de pâtisserie",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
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
app.include_router(notifications.router)
app.include_router(audit.router)
app.include_router(media.router)
app.include_router(procurement.router)
app.include_router(engagement.router)
app.include_router(shop_settings_router.router)
