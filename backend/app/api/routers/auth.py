"""Routeur REST d'authentification et de gestion des mots de passe.

Gère la connexion staff et client avec limitation de tentatives, l'inscription
client avec rapprochement par téléphone, le renouvellement par refresh token,
le changement de mot de passe et la réinitialisation par jeton temporaire signé.
"""

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, get_current_staff
from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import login_rate_limiter
from app.core.security import (
    create_access_token,
    create_password_reset_token,
    create_refresh_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.models import AuditLog, Customer, User
from app.schemas.auth import (
    ChangePasswordRequest,
    CustomerLoginRequest,
    CustomerOut,
    CustomerRegisterRequest,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    PasswordResetRequestOut,
    RefreshTokenRequest,
    StaffLoginRequest,
    TokenResponse,
    UserOut,
)

router = APIRouter(prefix="/api/auth", tags=["Authentification"])


def _rate_key(request: Request, identifier: str) -> str:
    """Construit la clé de limitation à partir de l'IP client et de l'identifiant."""
    client_ip = request.client.host if request.client else "unknown"
    return f"{client_ip}:{identifier.lower()}"


def _issue_staff_tokens(user: User) -> TokenResponse:
    """Génère une paire de jetons d'accès et de rafraîchissement pour le personnel."""
    roles = sorted(user.role_codes)
    claims = {"account_type": "staff", "roles": roles}
    return TokenResponse(
        access_token=create_access_token(subject=user.id, extra_claims=claims),
        refresh_token=create_refresh_token(subject=user.id, extra_claims=claims),
        account_type="staff",
        roles=roles,
    )


def _issue_customer_tokens(customer: Customer) -> TokenResponse:
    """Génère une paire de jetons d'accès et de rafraîchissement pour un client."""
    claims = {"account_type": "customer", "roles": ["customer"]}
    return TokenResponse(
        access_token=create_access_token(subject=customer.id, extra_claims=claims),
        refresh_token=create_refresh_token(subject=customer.id, extra_claims=claims),
        account_type="customer",
        roles=["customer"],
    )


@router.post("/staff/login", response_model=TokenResponse)
def staff_login(payload: StaffLoginRequest, request: Request, db: Session = Depends(get_db)):
    """Authentifie un membre du personnel par email et mot de passe."""
    key = _rate_key(request, f"staff:{payload.email}")
    login_rate_limiter.check(key)

    user = db.scalar(select(User).where(User.email == payload.email))
    if user is None or not user.is_active or not verify_password(payload.password, user.password_hash):
        login_rate_limiter.record_failure(key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Identifiants invalides",
        )
    login_rate_limiter.reset(key)
    return _issue_staff_tokens(user)


@router.get("/staff/me", response_model=UserOut)
def staff_me(current_user: User = Depends(get_current_staff)):
    """Retourne le profil du membre du personnel connecté."""
    return current_user


@router.post("/staff/change-password")
def staff_change_password(
    payload: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_staff),
):
    """Permet à un membre du personnel connecté de modifier son mot de passe."""
    if not verify_password(payload.current_password, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mot de passe actuel incorrect",
        )
    current_user.password_hash = hash_password(payload.new_password)
    db.add(
        AuditLog(
            user_id=current_user.id,
            action="change_password",
            entity_type="user",
            entity_id=str(current_user.id),
        )
    )
    db.commit()
    return {"message": "Mot de passe mis à jour avec succès"}


@router.post("/customer/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def customer_register(payload: CustomerRegisterRequest, db: Session = Depends(get_db)):
    """Crée un compte client ou rattache une fiche existante par numéro de téléphone."""
    existing = db.scalar(select(Customer).where(Customer.phone == payload.phone))
    if existing is not None:
        if existing.password_hash is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Un compte client existe déjà avec ce numéro de téléphone",
            )
        existing.first_name = payload.first_name
        existing.last_name = payload.last_name
        if payload.email:
            existing.email = payload.email
        existing.password_hash = hash_password(payload.password)
        customer = existing
    else:
        customer = Customer(
            first_name=payload.first_name,
            last_name=payload.last_name,
            phone=payload.phone,
            email=payload.email,
            password_hash=hash_password(payload.password),
        )
        db.add(customer)
    db.commit()
    db.refresh(customer)
    return _issue_customer_tokens(customer)


@router.post("/customer/login", response_model=TokenResponse)
def customer_login(payload: CustomerLoginRequest, request: Request, db: Session = Depends(get_db)):
    """Authentifie un client par numéro de téléphone et mot de passe."""
    key = _rate_key(request, f"customer:{payload.phone}")
    login_rate_limiter.check(key)

    customer = db.scalar(select(Customer).where(Customer.phone == payload.phone))
    if (
        customer is None
        or not customer.is_active
        or not customer.password_hash
        or not verify_password(payload.password, customer.password_hash)
    ):
        login_rate_limiter.record_failure(key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Numéro de téléphone ou mot de passe invalide",
        )
    login_rate_limiter.reset(key)
    return _issue_customer_tokens(customer)


@router.get("/customer/me", response_model=CustomerOut)
def customer_me(current_customer: Customer = Depends(get_current_customer)):
    """Retourne le profil du client connecté."""
    return current_customer


@router.post("/customer/change-password")
def customer_change_password(
    payload: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_customer: Customer = Depends(get_current_customer),
):
    """Permet à un client connecté de modifier son mot de passe."""
    if not current_customer.password_hash or not verify_password(
        payload.current_password, current_customer.password_hash
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mot de passe actuel incorrect",
        )
    current_customer.password_hash = hash_password(payload.new_password)
    db.commit()
    return {"message": "Mot de passe mis à jour avec succès"}


@router.post("/refresh", response_model=TokenResponse)
def refresh_session(payload: RefreshTokenRequest, db: Session = Depends(get_db)):
    """Renouvelle les jetons d'accès et de rafraîchissement à partir d'un refresh token valide."""
    try:
        claims = decode_access_token(payload.refresh_token, expected_type="refresh")
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Jeton de rafraîchissement invalide ou expiré",
        ) from exc

    account_type = claims.get("account_type")
    subject_id = int(claims["sub"])

    if account_type == "staff":
        user = db.get(User, subject_id)
        if user is None or not user.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Compte personnel inactif")
        return _issue_staff_tokens(user)

    if account_type == "customer":
        customer = db.get(Customer, subject_id)
        if customer is None or not customer.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Compte client inactif")
        return _issue_customer_tokens(customer)

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Type de compte inconnu")


@router.post("/password-reset/request", response_model=PasswordResetRequestOut)
def request_password_reset(payload: PasswordResetRequest, db: Session = Depends(get_db)):
    """Initie une réinitialisation de mot de passe sans exposer l'existence du compte en production."""
    generic_message = "Si un compte actif correspond à cet identifiant, un jeton de réinitialisation a été généré."
    reset_token: str | None = None

    if payload.account_type == "staff":
        user = db.scalar(select(User).where(User.email == payload.identifier, User.is_active.is_(True)))
        if user is not None:
            reset_token = create_password_reset_token(subject=user.id, account_type="staff")
    else:
        customer = db.scalar(
            select(Customer).where(Customer.phone == payload.identifier, Customer.is_active.is_(True))
        )
        if customer is not None:
            reset_token = create_password_reset_token(subject=customer.id, account_type="customer")

    # En production, le jeton ne doit jamais être renvoyé dans la réponse HTTP
    expose_debug_token = settings.ENVIRONMENT.lower() in ("development", "test")
    return PasswordResetRequestOut(
        message=generic_message,
        debug_reset_token=reset_token if expose_debug_token else None,
    )


@router.post("/password-reset/confirm")
def confirm_password_reset(payload: PasswordResetConfirmRequest, db: Session = Depends(get_db)):
    """Valide un jeton temporaire de réinitialisation et applique le nouveau mot de passe."""
    try:
        claims = decode_access_token(payload.reset_token, expected_type="password_reset")
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Jeton de réinitialisation invalide ou expiré",
        ) from exc

    account_type = claims.get("account_type")
    subject_id = int(claims["sub"])

    if account_type == "staff":
        user = db.get(User, subject_id)
        if user is None or not user.is_active:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Compte personnel introuvable")
        user.password_hash = hash_password(payload.new_password)
        db.add(
            AuditLog(
                user_id=user.id,
                action="password_reset",
                entity_type="user",
                entity_id=str(user.id),
            )
        )
        db.commit()
        return {"message": "Mot de passe réinitialisé avec succès"}

    if account_type == "customer":
        customer = db.get(Customer, subject_id)
        if customer is None or not customer.is_active:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Compte client introuvable")
        customer.password_hash = hash_password(payload.new_password)
        db.commit()
        return {"message": "Mot de passe réinitialisé avec succès"}

    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Jeton de réinitialisation invalide")
