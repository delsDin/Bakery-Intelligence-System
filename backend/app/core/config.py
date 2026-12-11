"""Configuration centrale de l'application backend.

Ce module charge et valide les paramètres d'environnement via Pydantic Settings
(connexion PostgreSQL, sécurité JWT, limitation de débit, stockage média et CORS).
"""

from functools import lru_cache
from urllib.parse import urlparse
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SECRET_KEY = "change-me-in-production-use-a-long-random-string"
DEFAULT_ADMIN_PASSWORD = "ChangeMe123!"
DEFAULT_WHATSAPP_VERIFY_TOKEN = "bakery-whatsapp-verify-token"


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
    TRUSTED_PROXY_HOSTS: str = "127.0.0.1,::1,testclient"

    # Configuration du stockage local des médias compressés en WebP
    MEDIA_DIR: str = "media"
    MEDIA_URL_PREFIX: str = "/media"
    PUBLIC_BASE_URL: str = ""
    MAX_UPLOAD_SIZE_MB: int = 5
    IMAGE_MAX_DIMENSION: int = 1600
    IMAGE_WEBP_QUALITY: int = 82

    CORS_ORIGINS: str = "http://localhost:5173,http://localhost:3000"

    # Normalisation téléphonique E.164 (indicatif pays par défaut sans le '+')
    DEFAULT_COUNTRY_CODE: str = "229"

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
    WHATSAPP_VERIFY_TOKEN: str = DEFAULT_WHATSAPP_VERIFY_TOKEN
    WHATSAPP_APP_SECRET: str = ""
    WHATSAPP_ACCESS_TOKEN: str = ""
    WHATSAPP_PHONE_NUMBER_ID: str = ""
    WHATSAPP_API_VERSION: str = "v21.0"
    WHATSAPP_DEFAULT_LANGUAGE: str = "fr"
    WHATSAPP_TEMPLATE_ORDER_UPDATE: str = ""
    WHATSAPP_DEBOUNCE_SECONDS: float = 0.0
    WHATSAPP_HANDOFF_AUTO_RESUME_HOURS: int = 10
    WHATSAPP_MAX_MEDIA_SIZE_MB: int = 10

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

    # Observabilité et suivi d'erreurs externe (Sentry optionnel)
    SENTRY_DSN: str = ""
    SENTRY_TRACES_SAMPLE_RATE: float = 0.1

    # Fournisseurs API LLM pour l'assistant WhatsApp hybride (multi-fournisseurs)
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-2.5-flash"
    GEMINI_API_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta"

    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-4o-mini"
    OPENAI_API_BASE_URL: str = "https://api.openai.com/v1"

    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_MODEL: str = "claude-3-5-haiku-latest"
    ANTHROPIC_API_BASE_URL: str = "https://api.anthropic.com/v1"

    CUSTOM_LLM_API_KEY: str = ""
    CUSTOM_LLM_MODEL: str = ""
    CUSTOM_LLM_API_BASE_URL: str = ""
    CUSTOM_LLM_SUPPORTS_VISION: bool = False

    # Transcription audio WhatsApp (Groq Whisper gratuit compatible OpenAI)
    GROQ_API_KEY: str = ""
    GROQ_API_BASE_URL: str = "https://api.groq.com/openai/v1"
    TRANSCRIPTION_MODEL: str = "whisper-large-v3"

    # Stockage objet Cloudflare R2 (compatible S3, repli automatique sur disque local si désactivé)
    R2_ENABLED: bool = False
    R2_ACCOUNT_ID: str = ""
    R2_ACCESS_KEY_ID: str = ""
    R2_SECRET_ACCESS_KEY: str = ""
    R2_BUCKET_NAME: str = ""
    R2_PRIVATE_BUCKET_NAME: str = ""
    R2_PUBLIC_BASE_URL: str = ""

    DEFAULT_ADMIN_EMAIL: str = "admin@bakery.com"
    DEFAULT_ADMIN_PASSWORD: str = DEFAULT_ADMIN_PASSWORD
    DEFAULT_ADMIN_NAME: str = "Administrateur Atelier"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        """Vérifie tous les garde-fous de configuration obligatoires en production."""
        if self.ENVIRONMENT.lower() != "production":
            return self

        errors: list[str] = []

        if self.SECRET_KEY == DEFAULT_SECRET_KEY or len(self.SECRET_KEY) < 32:
            errors.append(
                "SECRET_KEY doit être défini avec une clé aléatoire d'au moins 32 caractères."
            )

        if self.DEBUG:
            errors.append("DEBUG doit être désactivé (false) en production.")

        if self.DEFAULT_ADMIN_PASSWORD == DEFAULT_ADMIN_PASSWORD or len(self.DEFAULT_ADMIN_PASSWORD) < 12:
            errors.append(
                "DEFAULT_ADMIN_PASSWORD doit être modifié (12 caractères minimum) en production."
            )

        origins = self.cors_origins_list
        if not origins:
            errors.append("CORS_ORIGINS doit contenir au moins une origine HTTPS explicite en production.")
        else:
            for origin in origins:
                if origin == "*":
                    errors.append("CORS_ORIGINS ne peut pas contenir '*' en production.")
                    break
                parsed = urlparse(origin)
                host = (parsed.hostname or "").lower()
                if host in {"localhost", "127.0.0.1", "0.0.0.0"}:
                    errors.append(
                        f"CORS_ORIGINS ne peut pas autoriser l'origine locale '{origin}' en production."
                    )
                    break

        if self.WHATSAPP_ENABLED:
            if not self.WHATSAPP_APP_SECRET:
                errors.append("WHATSAPP_APP_SECRET est requis lorsque WHATSAPP_ENABLED=true.")
            if not self.WHATSAPP_ACCESS_TOKEN:
                errors.append("WHATSAPP_ACCESS_TOKEN est requis lorsque WHATSAPP_ENABLED=true.")
            if not self.WHATSAPP_PHONE_NUMBER_ID:
                errors.append("WHATSAPP_PHONE_NUMBER_ID est requis lorsque WHATSAPP_ENABLED=true.")
            if not self.WHATSAPP_VERIFY_TOKEN or self.WHATSAPP_VERIFY_TOKEN == DEFAULT_WHATSAPP_VERIFY_TOKEN:
                errors.append(
                    "WHATSAPP_VERIFY_TOKEN doit être personnalisé lorsque WHATSAPP_ENABLED=true."
                )

        if self.EMAIL_ENABLED:
            provider = self.EMAIL_PROVIDER.lower()
            if provider == "smtp":
                if not self.SMTP_HOST:
                    errors.append("SMTP_HOST est requis lorsque EMAIL_ENABLED=true avec EMAIL_PROVIDER=smtp.")
            elif provider == "http_api":
                if not self.EMAIL_API_URL or not self.EMAIL_API_KEY:
                    errors.append(
                        "EMAIL_API_URL et EMAIL_API_KEY sont requis lorsque EMAIL_ENABLED=true avec EMAIL_PROVIDER=http_api."
                    )
            else:
                errors.append("EMAIL_PROVIDER doit valoir 'smtp' ou 'http_api'.")
            if self.EMAIL_FROM.lower().endswith(".local"):
                errors.append("EMAIL_FROM doit utiliser un domaine réel (hors .local) en production.")

        if self.SMS_ENABLED:
            if not self.SMS_API_URL or not self.SMS_API_KEY:
                errors.append("SMS_API_URL et SMS_API_KEY sont requis lorsque SMS_ENABLED=true.")

        if self.MOBILE_MONEY_ENABLED:
            if not self.MOBILE_MONEY_API_URL or not self.MOBILE_MONEY_API_KEY:
                errors.append(
                    "MOBILE_MONEY_API_URL et MOBILE_MONEY_API_KEY sont requis lorsque MOBILE_MONEY_ENABLED=true."
                )
            if not self.MOBILE_MONEY_WEBHOOK_SECRET:
                errors.append(
                    "MOBILE_MONEY_WEBHOOK_SECRET est requis lorsque MOBILE_MONEY_ENABLED=true."
                )

        if errors:
            raise ValueError("Configuration de production invalide : " + " ".join(errors))
        return self

    @property
    def is_production(self) -> bool:
        """Indique si l'application s'exécute en environnement de production."""
        return self.ENVIRONMENT.lower() == "production"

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
