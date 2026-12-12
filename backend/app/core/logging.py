"""Configuration de la journalisation structurée au format JSON.

Fournit un formateur JSON standardisé incluant l'horodatage UTC, le niveau de
gravité, le nom du logger, le message et les métadonnées de requête HTTP afin
de faciliter la supervision en production.
"""

from datetime import datetime, timezone
import json
import logging
from typing import Any


class JsonLogFormatter(logging.Formatter):
    """Formate chaque enregistrement de log Python en objet JSON sur une ligne."""

    EXTRA_KEYS: tuple[str, ...] = (
        "request_id",
        "method",
        "path",
        "status_code",
        "duration_ms",
        "client_ip",
    )

    def format(self, record: logging.LogRecord) -> str:
        """Sérialise un LogRecord en chaîne JSON structurée."""
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in self.EXTRA_KEYS:
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> logging.Logger:
    """Configure le logger applicatif principal avec sortie JSON sur la console."""
    logger = logging.getLogger("bakery_api")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        logger.addHandler(handler)
    logger.propagate = False
    return logger

