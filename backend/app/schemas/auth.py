"""Schémas Pydantic pour l'authentification, le personnel, les rôles et les clients.

Ce module définit les contrats de validation des requêtes et réponses liés aux
jetons JWT, aux mots de passe, aux comptes personnel et aux fiches clients.
"""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.security import normalize_phone


class TokenResponse(BaseModel):
    """Réponse contenant les jetons JWT d'accès et de rafraîchissement."""

    access_token: str
    refresh_token: str | None = None
    token_type: str = "bearer"
    account_type: str
    roles: list[str] = []


class RefreshTokenRequest(BaseModel):
    """Requête de renouvellement de session à partir d'un jeton de rafraîchissement."""

    refresh_token: str = Field(min_length=10)


class ChangePasswordRequest(BaseModel):
    """Requête de changement de mot de passe pour un compte authentifié."""

    current_password: str = Field(min_length=6)
    new_password: str = Field(min_length=8)


class PasswordResetRequest(BaseModel):
    """Requête d'initiation de réinitialisation de mot de passe."""

    account_type: Literal["staff", "customer"]
    identifier: str = Field(min_length=4, max_length=255, description="Email pour staff ou téléphone pour client")


class PasswordResetRequestOut(BaseModel):
    """Réponse après demande de réinitialisation de mot de passe."""

    message: str
    debug_reset_token: str | None = None


class PasswordResetConfirmRequest(BaseModel):
    """Requête de confirmation de réinitialisation avec jeton temporaire."""

    reset_token: str = Field(min_length=10)
    new_password: str = Field(min_length=8)


class StaffLoginRequest(BaseModel):
    """Identifiants de connexion d'un membre du personnel."""

    email: EmailStr
    password: str = Field(min_length=6)


class CustomerRegisterRequest(BaseModel):
    """Données d'inscription d'un nouveau compte client."""

    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=6, max_length=30)
    email: EmailStr | None = None
    password: str = Field(min_length=8)
    referral_code: str | None = Field(default=None, max_length=24)

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str) -> str:
        """Normalise le numéro de téléphone pour éviter les doublons."""
        return normalize_phone(value)


class CustomerLoginRequest(BaseModel):
    """Identifiants de connexion d'un client par téléphone."""

    phone: str = Field(min_length=6, max_length=30)
    password: str = Field(min_length=6)

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str) -> str:
        """Normalise le numéro de téléphone avant recherche."""
        return normalize_phone(value)


class RoleOut(BaseModel):
    """Représentation publique d'un rôle personnel."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    code: str
    name: str
    description: str | None = None


class UserCreate(BaseModel):
    """Données de création d'un compte personnel avec rôles cumulables."""

    full_name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    phone: str | None = None
    password: str = Field(min_length=8)
    role_codes: list[str] = Field(min_length=1)


class UserUpdate(BaseModel):
    """Données de mise à jour partielle d'un compte personnel."""

    full_name: str | None = None
    phone: str | None = None
    is_active: bool | None = None
    role_codes: list[str] | None = None


class UserOut(BaseModel):
    """Représentation d'un membre du personnel."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    full_name: str
    email: EmailStr
    phone: str | None
    is_active: bool
    roles: list[RoleOut]
    created_at: datetime


class CustomerAddressCreate(BaseModel):
    """Données de création d'une adresse de livraison client."""

    label: str = "Domicile"
    street: str
    district: str | None = None
    city: str
    instructions: str | None = None
    is_default: bool = False


class CustomerAddressOut(CustomerAddressCreate):
    """Représentation d'une adresse client enregistrée."""

    model_config = ConfigDict(from_attributes=True)
    id: int


class CustomerCreate(BaseModel):
    """Données de création d'une fiche client par le personnel."""

    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=6, max_length=30)
    email: EmailStr | None = None
    preferences: str | None = None
    notes: str | None = None

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str) -> str:
        """Normalise le numéro de téléphone lors de la saisie manuelle."""
        return normalize_phone(value)


class CustomerUpdate(BaseModel):
    """Données de mise à jour d'une fiche client par le personnel."""

    first_name: str | None = None
    last_name: str | None = None
    email: EmailStr | None = None
    preferences: str | None = None
    notes: str | None = None
    is_active: bool | None = None


class CustomerSelfUpdate(BaseModel):
    """Données de mise à jour de son propre profil par un client."""

    first_name: str | None = None
    last_name: str | None = None
    email: EmailStr | None = None
    preferences: str | None = None


class CustomerOut(BaseModel):
    """Représentation standard d'un client."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    first_name: str
    last_name: str
    phone: str
    email: EmailStr | None
    preferences: str | None
    notes: str | None
    referral_code: str | None = None
    wallet_balance: Decimal = Decimal("0.00")
    is_active: bool
    addresses: list[CustomerAddressOut] = []
    created_at: datetime


class CustomerDetailOut(CustomerOut):
    """Fiche client enrichie avec ses indicateurs d'achat."""

    orders_count: int = 0
    total_spent: float = 0.0
    last_order_at: datetime | None = None
