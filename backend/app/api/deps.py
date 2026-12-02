"""Dépendances FastAPI d'authentification et de contrôle d'accès par rôles (RBAC).

Ce module extrait et valide les jetons JWT Bearer pour le personnel et les
clients, et expose la fabrique de dépendance require_roles pour protéger les
endpoints selon les rôles cumulables du personnel.
"""

from collections.abc import Callable

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.permissions import permission_registry
from app.core.security import decode_access_token
from app.models import Customer, User

bearer_scheme = HTTPBearer(auto_error=False)


def _decode_token_or_401(credentials: HTTPAuthorizationCredentials | None) -> dict:
    """Décode un jeton d'accès Bearer ou lève une erreur HTTP 401."""
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentification requise",
        )
    try:
        return decode_access_token(credentials.credentials, expected_type="access")
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Jeton d'authentification invalide ou expiré",
        ) from exc


def get_current_staff(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Retourne le membre du personnel authentifié à partir du jeton d'accès."""
    payload = _decode_token_or_401(credentials)
    if payload.get("account_type") != "staff":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Accès réservé au personnel de l'atelier",
        )
    user = db.get(User, int(payload["sub"]))
    if user is None or not user.is_active or payload.get("tv") != user.token_version:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session personnel invalide, expirée ou révoquée",
        )
    return user


def get_current_customer(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> Customer:
    """Retourne le client authentifié à partir du jeton d'accès."""
    payload = _decode_token_or_401(credentials)
    if payload.get("account_type") != "customer":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Accès réservé aux comptes clients",
        )
    customer = db.get(Customer, int(payload["sub"]))
    if customer is None or not customer.is_active or payload.get("tv") != customer.token_version:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session client invalide, expirée ou révoquée",
        )
    return customer


def get_optional_customer(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> Customer | None:
    """Retourne le client authentifié si un jeton client valide est présent, sinon None."""
    if credentials is None:
        return None
    try:
        payload = decode_access_token(credentials.credentials, expected_type="access")
    except jwt.PyJWTError:
        return None
    if payload.get("account_type") != "customer":
        return None
    customer = db.get(Customer, int(payload["sub"]))
    if customer is None or not customer.is_active or payload.get("tv") != customer.token_version:
        return None
    return customer


def require_roles(*allowed_roles: str) -> Callable[[User], User]:
    """Vérifie que l'utilisateur personnel possède le rôle admin ou un rôle autorisé."""
    allowed = set(allowed_roles)

    def checker(current_user: User = Depends(get_current_staff)) -> User:
        user_roles = current_user.role_codes
        if "admin" in user_roles or bool(user_roles & allowed):
            return current_user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permissions insuffisantes pour cette opération",
        )

    return checker


def require_permission(permission_code: str) -> Callable[[User], User]:
    """Vérifie que l'utilisateur personnel détient une permission granulaire de module."""

    def checker(current_user: User = Depends(get_current_staff)) -> User:
        if permission_registry.has_permission(current_user.role_codes, permission_code):
            return current_user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission manquante pour cette opération : {permission_code}",
        )

    return checker
