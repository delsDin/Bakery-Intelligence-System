from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer, get_current_staff
from app.core.database import get_db
from app.core.rate_limit import login_rate_limiter
from app.core.security import create_access_token, hash_password, verify_password
from app.models import Customer, User
from app.schemas.auth import (
    CustomerLoginRequest,
    CustomerOut,
    CustomerRegisterRequest,
    StaffLoginRequest,
    TokenResponse,
    UserOut,
)

router = APIRouter(prefix="/api/auth", tags=["Authentification"])


def _rate_key(request: Request, identifier: str) -> str:
    client_ip = request.client.host if request.client else "unknown"
    return f"{client_ip}:{identifier.lower()}"


@router.post("/staff/login", response_model=TokenResponse)
def staff_login(payload: StaffLoginRequest, request: Request, db: Session = Depends(get_db)):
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
    roles = sorted(user.role_codes)
    token = create_access_token(
        subject=user.id,
        extra_claims={"account_type": "staff", "roles": roles},
    )
    return TokenResponse(access_token=token, account_type="staff", roles=roles)


@router.get("/staff/me", response_model=UserOut)
def staff_me(current_user: User = Depends(get_current_staff)):
    return current_user


@router.post("/customer/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def customer_register(payload: CustomerRegisterRequest, db: Session = Depends(get_db)):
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

    token = create_access_token(
        subject=customer.id,
        extra_claims={"account_type": "customer", "roles": ["customer"]},
    )
    return TokenResponse(access_token=token, account_type="customer", roles=["customer"])


@router.post("/customer/login", response_model=TokenResponse)
def customer_login(payload: CustomerLoginRequest, request: Request, db: Session = Depends(get_db)):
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
    token = create_access_token(
        subject=customer.id,
        extra_claims={"account_type": "customer", "roles": ["customer"]},
    )
    return TokenResponse(access_token=token, account_type="customer", roles=["customer"])


@router.get("/customer/me", response_model=CustomerOut)
def customer_me(current_customer: Customer = Depends(get_current_customer)):
    return current_customer
