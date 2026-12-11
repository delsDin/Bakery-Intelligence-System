"""Routeur REST d'authentification, révocation de sessions et mots de passe.

Gère la connexion staff et client avec limitation de tentatives, l'inscription
client avec normalisation téléphonique, le renouvellement par refresh token,
la révocation globale de sessions, le changement de mot de passe et la
réinitialisation par jeton temporaire à usage unique.
"""

from datetime import datetime, timezone
import hmac
import secrets
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, get_current_staff
from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import login_rate_limiter
from app.core.security import (
    create_access_token,
    create_password_reset_token,
    create_phone_claim_token,
    create_refresh_token,
    decode_access_token,
    hash_password,
    hash_phone_claim_otp,
    hash_phone_claim_phone,
    normalize_phone,
    verify_password,
)
from app.models import AuditLog, Customer, User
from app.modules.customers import notification_service
from app.modules.referrals import service as referral_service
from app.modules.customers.schemas import CustomerSelfOut
from app.modules.core_auth.schemas import (
    ChangePasswordRequest,
    CustomerClaimRequest,
    CustomerClaimRequestOut,
    CustomerLoginRequest,
    CustomerRegisterRequest,
    MessageOut,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    PasswordResetRequestOut,
    RefreshTokenRequest,
    StaffLoginRequest,
    TokenResponse,
    UserOut,
)

router = APIRouter(prefix="/api/auth", tags=["Authentification"])


def _trusted_proxy_hosts() -> set[str]:
    """Retourne l'ensemble des hôtes proxy autorisés à fournir X-Forwarded-For."""
    return {h.strip() for h in (settings.TRUSTED_PROXY_HOSTS or "").split(",") if h.strip()}


def _client_ip(request: Request) -> str:
    """Extrait l'IP client sans faire confiance à X-Forwarded-For hors proxies de confiance."""
    direct_host = request.client.host if request.client else "unknown"
    forwarded = request.headers.get("X-Forwarded-For")
    trusted = _trusted_proxy_hosts()
    if forwarded and direct_host in trusted:
        hops = [part.strip() for part in forwarded.split(",") if part.strip()]
        for hop in reversed(hops):
            if hop not in trusted:
                return hop
        if hops:
            return hops[0]
    return direct_host


def _rate_key(request: Request, identifier: str) -> str:
    """Construit la clé de limitation à partir de l'IP réelle et de l'identifiant."""
    return f"{_client_ip(request)}:{identifier.lower()}"


def _issue_staff_tokens(user: User) -> TokenResponse:
    """Génère une paire de jetons d'accès et de rafraîchissement pour le personnel."""
    roles = sorted(user.role_codes)
    claims = {"account_type": "staff", "roles": roles, "tv": user.token_version}
    return TokenResponse(
        access_token=create_access_token(subject=user.id, extra_claims=claims),
        refresh_token=create_refresh_token(subject=user.id, extra_claims=claims),
        account_type="staff",
        roles=roles,
    )


def _issue_customer_tokens(customer: Customer) -> TokenResponse:
    """Génère une paire de jetons d'accès et de rafraîchissement pour un client."""
    claims = {"account_type": "customer", "roles": ["customer"], "tv": customer.token_version}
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


@router.post("/staff/logout-all", response_model=MessageOut)
def staff_logout_all(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_staff),
):
    """Révoque immédiatement toutes les sessions actives du membre du personnel."""
    current_user.token_version += 1
    db.add(
        AuditLog(
            user_id=current_user.id,
            action="logout_all_sessions",
            entity_type="user",
            entity_id=str(current_user.id),
        )
    )
    db.commit()
    return {"message": "Toutes les sessions ont été révoquées"}


@router.post("/staff/change-password", response_model=MessageOut)
def staff_change_password(
    payload: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_staff),
):
    """Modifie le mot de passe du personnel et invalide toutes les sessions antérieures."""
    if not verify_password(payload.current_password, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mot de passe actuel incorrect",
        )
    current_user.password_hash = hash_password(payload.new_password)
    current_user.token_version += 1
    db.add(
        AuditLog(
            user_id=current_user.id,
            action="change_password",
            entity_type="user",
            entity_id=str(current_user.id),
        )
    )
    db.commit()
    return {"message": "Mot de passe mis à jour et sessions précédentes révoquées"}


@router.post("/customer/claim/request", response_model=CustomerClaimRequestOut)
def request_customer_phone_claim(
    payload: CustomerClaimRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """Envoie un code OTP temporaire pour vérifier la possession d'un numéro avant rattachement d'une fiche."""
    ip_key = _rate_key(request, f"customer_claim:{payload.phone}")
    phone_global_key = f"global:customer_claim:{payload.phone}"
    login_rate_limiter.check(ip_key)
    login_rate_limiter.check(phone_global_key)
    login_rate_limiter.record_failure(ip_key)
    login_rate_limiter.record_failure(phone_global_key)

    generic_message = (
        "Si une fiche client sans mot de passe correspond à ce numéro, un code de vérification OTP a été envoyé."
    )
    otp_code: str | None = None

    existing = db.scalar(
        select(Customer).where(
            Customer.phone == payload.phone,
            Customer.password_hash.is_(None),
            Customer.is_active.is_(True),
        )
    )
    if existing is not None:
        otp_code = f"{secrets.randbelow(1_000_000):06d}"
        claim_token = create_phone_claim_token(phone=existing.phone, otp=otp_code)
        notification_service.notify_phone_claim_otp(db, customer=existing, otp_code=otp_code)
    else:
        # Structure JWT strictement identique (aucun ID client, secret aléatoire non-6-chiffres)
        claim_token = create_phone_claim_token(phone=payload.phone, otp=secrets.token_hex(12))

    expose_debug = settings.ENVIRONMENT.lower() in ("development", "test")
    return CustomerClaimRequestOut(
        message=generic_message,
        claim_token=claim_token,
        debug_otp=otp_code if expose_debug else None,
    )


@router.post("/customer/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def customer_register(payload: CustomerRegisterRequest, request: Request, db: Session = Depends(get_db)):
    """Crée un compte client ou rattache une fiche existante après vérification OTP du téléphone."""
    key = _rate_key(request, "customer_register")
    login_rate_limiter.check(key)
    login_rate_limiter.record_failure(key)

    existing = db.scalar(select(Customer).where(Customer.phone == payload.phone))
    if existing is not None:
        if not existing.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ce compte client est désactivé",
            )
        if existing.password_hash is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Un compte client existe déjà avec ce numéro de téléphone",
            )
        if not payload.claim_token or not payload.claim_otp:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "Une fiche client existe déjà pour ce numéro. "
                    "Vérifiez la possession du numéro par OTP via /api/auth/customer/claim/request "
                    "avant de rattacher ce compte."
                ),
            )
        otp_ip_key = _rate_key(request, f"customer_claim_verify:{payload.phone}")
        otp_global_key = f"global:customer_claim_verify:{payload.phone}"
        login_rate_limiter.check(otp_ip_key)
        login_rate_limiter.check(otp_global_key)
        try:
            claims = decode_access_token(payload.claim_token, expected_type="phone_claim_otp")
        except jwt.PyJWTError as exc:
            login_rate_limiter.record_failure(otp_ip_key)
            login_rate_limiter.record_failure(otp_global_key)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Jeton ou code OTP de vérification invalide ou expiré.",
            ) from exc

        jti = str(claims.get("sub") or "")
        otp_jti_key = f"global:customer_claim_jti:{jti}"
        login_rate_limiter.check(otp_jti_key)

        expected_ph = str(claims.get("ph") or "")
        expected_oh = str(claims.get("oh") or "")
        provided_ph = hash_phone_claim_phone(existing.phone)
        provided_oh = hash_phone_claim_otp(payload.claim_otp, jti=jti, phone=existing.phone)
        if (
            not jti
            or not expected_ph
            or not expected_oh
            or not hmac.compare_digest(expected_ph, provided_ph)
            or not hmac.compare_digest(expected_oh, provided_oh)
        ):
            login_rate_limiter.record_failure(otp_ip_key)
            login_rate_limiter.record_failure(otp_global_key)
            login_rate_limiter.record_failure(otp_jti_key)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Jeton ou code OTP de vérification invalide ou expiré.",
            )
        login_rate_limiter.reset(otp_ip_key)
        login_rate_limiter.reset(otp_global_key)
        login_rate_limiter.reset(otp_jti_key)

        if payload.email:
            norm_email = str(payload.email).strip().lower()
            email_conflict = db.scalar(
                select(Customer).where(func.lower(Customer.email) == norm_email, Customer.id != existing.id)
            )
            if email_conflict is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Cette adresse e-mail est déjà utilisée",
                )
            existing.email = norm_email
        existing.first_name = payload.first_name
        existing.last_name = payload.last_name
        existing.password_hash = hash_password(payload.password)
        existing.phone_verified_at = datetime.now(timezone.utc)
        customer = existing
    else:
        norm_email = str(payload.email).strip().lower() if payload.email else None
        if norm_email:
            email_conflict = db.scalar(select(Customer).where(func.lower(Customer.email) == norm_email))
            if email_conflict is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Cette adresse e-mail est déjà utilisée",
                )
        customer = Customer(
            first_name=payload.first_name,
            last_name=payload.last_name,
            phone=payload.phone,
            email=norm_email,
            password_hash=hash_password(payload.password),
        )
        db.add(customer)
    try:
        db.flush()
        referral_service.ensure_customer_referral_code(db, customer)
        if payload.referral_code:
            referral_service.attach_referral(db, referred=customer, referral_code=payload.referral_code)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflit d'unicité lors de l'inscription (téléphone ou e-mail déjà utilisé).",
        ) from exc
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


@router.get("/customer/me", response_model=CustomerSelfOut)
def customer_me(current_customer: Customer = Depends(get_current_customer)):
    """Retourne le profil du client connecté (sans notes internes du personnel)."""
    return current_customer


@router.post("/customer/logout-all", response_model=MessageOut)
def customer_logout_all(
    db: Session = Depends(get_db),
    current_customer: Customer = Depends(get_current_customer),
):
    """Révoque immédiatement toutes les sessions actives du client connecté."""
    current_customer.token_version += 1
    db.commit()
    return {"message": "Toutes les sessions ont été révoquées"}


@router.post("/customer/change-password", response_model=MessageOut)
def customer_change_password(
    payload: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_customer: Customer = Depends(get_current_customer),
):
    """Modifie le mot de passe du client et invalide toutes les sessions antérieures."""
    if not current_customer.password_hash or not verify_password(
        payload.current_password, current_customer.password_hash
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mot de passe actuel incorrect",
        )
    current_customer.password_hash = hash_password(payload.new_password)
    current_customer.token_version += 1
    db.commit()
    return {"message": "Mot de passe mis à jour et sessions précédentes révoquées"}


@router.post("/refresh", response_model=TokenResponse)
def refresh_session(payload: RefreshTokenRequest, db: Session = Depends(get_db)):
    """Renouvelle les jetons d'accès et de rafraîchissement si la session n'est pas révoquée."""
    try:
        claims = decode_access_token(payload.refresh_token, expected_type="refresh")
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Jeton de rafraîchissement invalide ou expiré",
        ) from exc

    account_type = claims.get("account_type")
    subject_id = int(claims["sub"])
    token_ver = claims.get("tv")

    if account_type == "staff":
        user = db.get(User, subject_id)
        if user is None or not user.is_active or token_ver != user.token_version:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session personnel révoquée")
        return _issue_staff_tokens(user)

    if account_type == "customer":
        customer = db.get(Customer, subject_id)
        if customer is None or not customer.is_active or token_ver != customer.token_version:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session client révoquée")
        return _issue_customer_tokens(customer)

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Type de compte inconnu")


@router.post("/password-reset/request", response_model=PasswordResetRequestOut)
def request_password_reset(payload: PasswordResetRequest, request: Request, db: Session = Depends(get_db)):
    """Initie une réinitialisation à usage unique sous contrôle de débit."""
    key = _rate_key(request, f"reset:{payload.account_type}")
    login_rate_limiter.check(key)
    login_rate_limiter.record_failure(key)

    generic_message = "Si un compte actif correspond à cet identifiant, un jeton de réinitialisation a été généré."
    reset_token: str | None = None

    if payload.account_type == "staff":
        user = db.scalar(select(User).where(User.email == payload.identifier, User.is_active.is_(True)))
        if user is not None:
            reset_token = create_password_reset_token(
                subject=user.id, account_type="staff", token_version=user.token_version
            )
            notification_service.notify_password_reset(
                db, reset_token=reset_token, recipient_email=user.email
            )
    else:
        normalized = normalize_phone(payload.identifier)
        customer = db.scalar(
            select(Customer).where(
                Customer.phone == normalized,
                Customer.is_active.is_(True),
                Customer.password_hash.is_not(None),
            )
        )
        if customer is not None:
            reset_token = create_password_reset_token(
                subject=customer.id, account_type="customer", token_version=customer.token_version
            )
            notification_service.notify_password_reset(
                db, reset_token=reset_token, customer=customer
            )

    expose_debug_token = settings.ENVIRONMENT.lower() in ("development", "test")
    return PasswordResetRequestOut(
        message=generic_message,
        debug_reset_token=reset_token if expose_debug_token else None,
    )


@router.post("/password-reset/confirm", response_model=MessageOut)
def confirm_password_reset(payload: PasswordResetConfirmRequest, db: Session = Depends(get_db)):
    """Valide un jeton temporaire à usage unique, met à jour le mot de passe et révoque les sessions."""
    try:
        claims = decode_access_token(payload.reset_token, expected_type="password_reset")
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Jeton de réinitialisation invalide ou expiré",
        ) from exc

    account_type = claims.get("account_type")
    subject_id = int(claims["sub"])
    token_ver = claims.get("tv")

    if account_type == "staff":
        user = db.get(User, subject_id)
        if user is None or not user.is_active or token_ver != user.token_version:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Jeton de réinitialisation déjà utilisé ou invalide",
            )
        user.password_hash = hash_password(payload.new_password)
        user.token_version += 1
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
        if (
            customer is None
            or not customer.is_active
            or customer.password_hash is None
            or token_ver != customer.token_version
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Jeton de réinitialisation déjà utilisé ou invalide",
            )
        customer.password_hash = hash_password(payload.new_password)
        customer.token_version += 1
        db.commit()
        return {"message": "Mot de passe réinitialisé avec succès"}

    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Jeton de réinitialisation invalide")
