"""Configuration centrale de l'application backend.

Ce module charge et valide les paramètres d'environnement via Pydantic Settings
(connexion PostgreSQL, sécurité JWT, limitation de débit, stockage média et CORS).
"""

from functools import lru_cache
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SECRET_KEY = "change-me-in-production-use-a-long-random-string"


class Settings(BaseSettings):
    """Paramètres globaux de l'application chargés depuis les variables d'environnement."""

    APP_NAME: str = "Bakery Intelligence System API"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True

    DATABASE_URL: str = "postgresql+psycopg://bakery:bakery_password@localhost:5432/bakery_db"

    SECRET_KEY: str = DEFAULT_SECRET_KEY
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    PASSWORD_RESET_TOKEN_EXPIRE_MINUTES: int = 30

    LOGIN_RATE_LIMIT_MAX_ATTEMPTS: int = 5
    LOGIN_RATE_LIMIT_WINDOW_SECONDS: int = 300
    ASSISTANT_RATE_LIMIT_MAX_REQUESTS: int = 30
    ASSISTANT_RATE_LIMIT_WINDOW_SECONDS: int = 60

    # Configuration du stockage local des médias compressés en WebP
    MEDIA_DIR: str = "media"
    MEDIA_URL_PREFIX: str = "/media"
    MAX_UPLOAD_SIZE_MB: int = 5
    IMAGE_MAX_DIMENSION: int = 1600
    IMAGE_WEBP_QUALITY: int = 82

    CORS_ORIGINS: str = "http://localhost:5173,http://localhost:3000"

    # Activation modulaire des fonctionnalités (CSV de noms de modules désactivés)
    DISABLED_MODULES: str = ""
    FEATURE_GUEST_CHECKOUT: bool = True

    # Politique de conservation et purge des données (en jours)
    RETENTION_BEHAVIOR_EVENTS_DAYS: int = 180
    RETENTION_NOTIFICATIONS_DAYS: int = 90
    RETENTION_SALES_FORECASTS_DAYS: int = 180
    RETENTION_AUDIT_LOGS_DAYS: int = 365
    RETENTION_DELIVERY_PROOFS_DAYS: int = 90
    RETENTION_ARCHIVE_DIR: str = "archives"

    # Configuration WhatsApp Cloud API (Meta)
    WHATSAPP_ENABLED: bool = False
    WHATSAPP_VERIFY_TOKEN: str = "bakery-whatsapp-verify-token"
    WHATSAPP_APP_SECRET: str = ""
    WHATSAPP_ACCESS_TOKEN: str = ""
    WHATSAPP_PHONE_NUMBER_ID: str = ""
    WHATSAPP_API_VERSION: str = "v21.0"

    # Configuration Email (SMTP ou API HTTP JSON)
    EMAIL_ENABLED: bool = False
    EMAIL_PROVIDER: str = "smtp"
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_USE_TLS: bool = True
    EMAIL_FROM: str = "no-reply@bakery.local"
    EMAIL_API_URL: str = ""
    EMAIL_API_KEY: str = ""

    # Configuration SMS (passerelle HTTP JSON)
    SMS_ENABLED: bool = False
    SMS_API_URL: str = ""
    SMS_API_KEY: str = ""
    SMS_SENDER_ID: str = "Bakery"

    # Configuration Mobile Money (opérateur ou agrégateur HTTP)
    MOBILE_MONEY_ENABLED: bool = False
    MOBILE_MONEY_PROVIDER: str = "generic"
    MOBILE_MONEY_API_URL: str = ""
    MOBILE_MONEY_API_KEY: str = ""
    MOBILE_MONEY_WEBHOOK_SECRET: str = ""
    MOBILE_MONEY_CURRENCY: str = "XOF"

    DEFAULT_ADMIN_EMAIL: str = "admin@bakery.com"
    DEFAULT_ADMIN_PASSWORD: str = "ChangeMe123!"
    DEFAULT_ADMIN_NAME: str = "Administrateur Atelier"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        """Vérifie qu'une clé secrète robuste est définie en environnement de production."""
        if self.ENVIRONMENT.lower() == "production":
            if self.SECRET_KEY == DEFAULT_SECRET_KEY or len(self.SECRET_KEY) < 32:
                raise ValueError(
                    "En production, SECRET_KEY doit être défini avec une clé aléatoire d'au moins 32 caractères."
                )
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        """Retourne la liste nettoyée des origines CORS autorisées."""
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @property
    def max_upload_size_bytes(self) -> int:
        """Convertit la taille maximale d'upload en octets."""
        return self.MAX_UPLOAD_SIZE_MB * 1024 * 1024

    @property
    def disabled_modules_set(self) -> frozenset[str]:
        """Retourne l'ensemble normalisé des noms de modules désactivés."""
        return frozenset(
            item.strip().lower()
            for item in self.DISABLED_MODULES.split(",")
            if item.strip()
        )


@lru_cache
def get_settings() -> Settings:
    """Retourne l'instance unique (mise en cache) des paramètres applicatifs."""
    return Settings()


settings = get_settings()
