"""Schémas Pydantic pour l'authentification, le personnel, les rôles et les clients.

Ce module définit les contrats de validation des requêtes et réponses liés aux
jetons JWT, aux mots de passe, aux comptes personnel et aux fiches clients.
"""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.security import validate_e164_phone


class MessageOut(BaseModel):
    """Réponse textuelle standard d'une opération d'authentification ou de sécurité."""

    message: str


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


class CustomerClaimRequest(BaseModel):
    """Demande d'envoi d'un code OTP avant rattachement d'une fiche client existante."""

    phone: str = Field(min_length=6, max_length=30)

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str) -> str:
        """Normalise et valide le numéro de téléphone au format E.164."""
        return validate_e164_phone(value)


class CustomerClaimRequestOut(BaseModel):
    """Réponse après demande de vérification OTP d'une fiche client existante."""

    message: str
    claim_token: str | None = None
    debug_otp: str | None = None


class CustomerRegisterRequest(BaseModel):
    """Données d'inscription d'un nouveau compte client (ou rattachement vérifié par OTP)."""

    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=6, max_length=30)
    email: EmailStr | None = None
    password: str = Field(min_length=8)
    referral_code: str | None = Field(default=None, max_length=24)
    claim_token: str | None = Field(default=None, min_length=10)
    claim_otp: str | None = Field(default=None, min_length=6, max_length=6)

    @field_validator("first_name", "last_name")
    @classmethod
    def clean_names(cls, value: str) -> str:
        """Supprime les espaces superflus et rejette un nom ou prénom vide."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Ce champ ne peut pas être vide.")
        return cleaned

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str) -> str:
        """Normalise et valide le numéro de téléphone au format E.164."""
        return validate_e164_phone(value)


class CustomerLoginRequest(BaseModel):
    """Identifiants de connexion d'un client par téléphone."""

    phone: str = Field(min_length=6, max_length=30)
    password: str = Field(min_length=6)

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str) -> str:
        """Normalise et valide le numéro de téléphone avant recherche."""
        return validate_e164_phone(value)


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

