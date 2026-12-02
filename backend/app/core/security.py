"""Utilitaires de sécurité pour le hachage de mots de passe et les jetons JWT.

Ce module fournit les fonctions de hachage et vérification bcrypt ainsi que la
génération et la validation des jetons JWT d'accès, de rafraîchissement et de
réinitialisation de mot de passe.
"""

from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt

from app.core.config import settings


def hash_password(password: str) -> str:
    """Hache un mot de passe en clair avec bcrypt et un sel aléatoire."""
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Vérifie qu'un mot de passe en clair correspond à son empreinte bcrypt."""
    return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))


def _build_token(
    subject: str | int,
    token_type: str,
    expires_delta: timedelta,
    extra_claims: dict[str, Any] | None = None,
) -> str:
    """Construit et signe un jeton JWT typé."""
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": str(subject),
        "type": token_type,
        "iat": now,
        "exp": now + expires_delta,
    }
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def create_access_token(
    subject: str | int,
    extra_claims: dict[str, Any] | None = None,
    expires_delta: timedelta | None = None,
) -> str:
    """Génère un jeton JWT d'accès de courte durée."""
    delta = expires_delta or timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    return _build_token(subject=subject, token_type="access", expires_delta=delta, extra_claims=extra_claims)


def create_refresh_token(
    subject: str | int,
    extra_claims: dict[str, Any] | None = None,
    expires_delta: timedelta | None = None,
) -> str:
    """Génère un jeton JWT de rafraîchissement de plus longue durée."""
    delta = expires_delta or timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    return _build_token(subject=subject, token_type="refresh", expires_delta=delta, extra_claims=extra_claims)


def create_password_reset_token(
    subject: str | int,
    account_type: str,
    expires_delta: timedelta | None = None,
) -> str:
    """Génère un jeton JWT temporaire dédié à la réinitialisation de mot de passe."""
    delta = expires_delta or timedelta(minutes=settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES)
    return _build_token(
        subject=subject,
        token_type="password_reset",
        expires_delta=delta,
        extra_claims={"account_type": account_type},
    )


def decode_access_token(token: str, expected_type: str | None = "access") -> dict[str, Any]:
    """Décode un jeton JWT et vérifie optionnellement son type attendu.

    Args:
        token: Chaîne JWT encodée.
        expected_type: Type attendu (access, refresh, password_reset) ou None.

    Raises:
        jwt.InvalidTokenError: Si le jeton est invalide, expiré ou de mauvais type.
    """
    payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    if expected_type is not None and payload.get("type") != expected_type:
        raise jwt.InvalidTokenError(f"Type de jeton invalide : attendu {expected_type}")
    return payload
