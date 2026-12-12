"""Utilitaires de sécurité pour le hachage, la normalisation et les jetons JWT.

Fournit le hachage bcrypt, la normalisation canonique des numéros de téléphone
ainsi que la génération et la validation des jetons JWT d'accès, de
rafraîchissement et de réinitialisation de mot de passe liés à token_version.
"""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets
from typing import Any
from urllib.parse import urlsplit

import bcrypt
import jwt

from app.core.config import settings

_PHONE_STRIP_RE = re.compile(r"[\s().-]+")


def validate_safe_image_url(url: str | None) -> str | None:
    """Valide qu'une URL d'image utilise un schéma sûr (/media/... ou HTTPS).

    En dehors de la production, le schéma HTTP est également accepté pour les
    environnements locaux et de test. Les schémas dangereux (javascript:, data:,
    file:, etc.) ainsi que les séquences de traversée de répertoire sont rejetés.
    """
    if url is None:
        return None
    cleaned = url.strip()
    if not cleaned:
        return None

    media_prefix = settings.MEDIA_URL_PREFIX.rstrip("/") + "/"
    if cleaned.startswith(media_prefix) or cleaned.startswith("/api/media/private/"):
        if ".." in cleaned or "\\" in cleaned:
            raise ValueError("Chemin média invalide")
        return cleaned

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    allowed_schemes = {"https"} if settings.ENVIRONMENT.lower() == "production" else {"https", "http"}
    if scheme in allowed_schemes and parsed.netloc:
        return cleaned

    raise ValueError("URL d'image invalide : seuls les chemins /media/... et les URL HTTPS sont autorisés")


def normalize_phone(raw_phone: str) -> str:
    """Normalise un numéro de téléphone au format canonique E.164 (+<indicatif><numéro>).

    Utilise `settings.DEFAULT_COUNTRY_CODE` (ex. `229`) lorsqu'aucun indicatif international
    n'est présent, tout en préservant les numéros internationaux déjà préfixés par `+` ou `00`.
    """
    cleaned = _PHONE_STRIP_RE.sub("", (raw_phone or "").strip())
    if not cleaned:
        return ""
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    if cleaned.startswith("+"):
        digits = re.sub(r"\D", "", cleaned[1:])
        return f"+{digits}" if digits else ""
    digits = re.sub(r"\D", "", cleaned)
    if not digits:
        return ""
    cc = re.sub(r"\D", "", settings.DEFAULT_COUNTRY_CODE or "229") or "229"
    if digits.startswith(cc) and len(digits) >= len(cc) + 6:
        return f"+{digits}"
    return f"+{cc}{digits}"


_E164_PHONE_RE = re.compile(r"^\+\d{8,15}$")


def validate_e164_phone(raw_phone: str) -> str:
    """Normalise puis valide qu'un téléphone respecte le format E.164 (+ suivi de 8 à 15 chiffres)."""
    normalized = normalize_phone(raw_phone)
    if not _E164_PHONE_RE.match(normalized):
        raise ValueError("Numéro de téléphone invalide (format E.164 attendu, 8 à 15 chiffres).")
    return normalized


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
    token_version: int,
    expires_delta: timedelta | None = None,
) -> str:
    """Génère un jeton temporaire à usage unique lié à la version de session du compte."""
    delta = expires_delta or timedelta(minutes=settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES)
    return _build_token(
        subject=subject,
        token_type="password_reset",
        expires_delta=delta,
        extra_claims={"account_type": account_type, "tv": token_version},
    )


def hash_phone_claim_phone(phone: str) -> str:
    """Calcule un HMAC-SHA256 du numéro de téléphone lié à SECRET_KEY (évite toute fuite en clair dans le JWT)."""
    return hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        f"phone:{phone.strip()}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def hash_phone_claim_otp(otp: str, *, jti: str = "", phone: str = "") -> str:
    """Calcule un HMAC-SHA256 du code OTP lié au défi (jti), au téléphone et à SECRET_KEY."""
    payload = f"otp:{jti}:{phone.strip()}:{otp.strip()}" if jti else otp.strip()
    return hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def create_phone_claim_token(
    phone: str,
    otp: str,
    expires_delta: timedelta | None = None,
) -> str:
    """Génère un jeton signé temporaire à structure identique (sans ID client) pour vérification OTP."""
    delta = expires_delta or timedelta(minutes=10)
    jti = secrets.token_hex(12)
    return _build_token(
        subject=jti,
        token_type="phone_claim_otp",
        expires_delta=delta,
        extra_claims={
            "ph": hash_phone_claim_phone(phone),
            "oh": hash_phone_claim_otp(otp, jti=jti, phone=phone),
        },
    )


def decode_access_token(token: str, expected_type: str | None = "access") -> dict[str, Any]:
    """Décode un jeton JWT et vérifie optionnellement son type attendu."""
    payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    if expected_type is not None and payload.get("type") != expected_type:
        raise jwt.InvalidTokenError(f"Type de jeton invalide : attendu {expected_type}")
    return payload
