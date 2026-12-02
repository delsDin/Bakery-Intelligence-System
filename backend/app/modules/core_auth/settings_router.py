"""Routeur REST pour les paramètres globaux de l'atelier et du site vitrine.

Permet aux visiteurs de lire les informations publiques (horaires, créneaux,
délais minimum, moyens de paiement) et à l'administrateur de les modifier sans
redéploiement.
"""

from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.modules.core_auth.permissions import CORE_SETTINGS_MANAGE
from app.core.database import get_db
from app.models import AuditLog, ShopSettings, User

router = APIRouter(prefix="/api/settings", tags=["Paramètres de l'atelier"])


class ShopSettingsOut(BaseModel):
    """Représentation complète des paramètres de l'atelier."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    shop_name: str
    phone: str | None
    email: EmailStr | None
    address: str | None
    opening_hours: str | None
    min_order_hours: int
    available_slots: str | None
    accept_cash: bool
    accept_mobile_money: bool
    loyalty_orders_threshold: int
    loyalty_reward_description: str
    referral_enabled: bool
    referral_reward_type: str
    referral_reward_value: Decimal
    referral_reward_label: str
    referral_min_order_amount: Decimal
    about_text: str | None


class ShopSettingsUpdate(BaseModel):
    """Mise à jour partielle des paramètres de l'atelier par l'administrateur."""

    shop_name: str | None = Field(default=None, min_length=2, max_length=160)
    phone: str | None = None
    email: EmailStr | None = None
    address: str | None = None
    opening_hours: str | None = None
    min_order_hours: int | None = Field(default=None, ge=0)
    available_slots: str | None = None
    accept_cash: bool | None = None
    accept_mobile_money: bool | None = None
    loyalty_orders_threshold: int | None = Field(default=None, ge=1)
    loyalty_reward_description: str | None = None
    referral_enabled: bool | None = None
    referral_reward_type: Literal["wallet_credit", "discount", "gift"] | None = None
    referral_reward_value: Decimal | None = Field(default=None, ge=0)
    referral_reward_label: str | None = None
    referral_min_order_amount: Decimal | None = Field(default=None, ge=0)
    about_text: str | None = None


def _get_or_create_settings(db: Session) -> ShopSettings:
    """Retourne la ligne singleton des paramètres ou l'initialise par défaut."""
    cfg = db.get(ShopSettings, 1)
    if cfg is None:
        cfg = ShopSettings(id=1)
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


@router.get("/public", response_model=ShopSettingsOut)
def get_public_settings(db: Session = Depends(get_db)):
    """Retourne les paramètres publics nécessaires au site vitrine et au checkout."""
    return _get_or_create_settings(db)


@router.get("", response_model=ShopSettingsOut)
def get_admin_settings(
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CORE_SETTINGS_MANAGE)),
):
    """Retourne les paramètres de l'atelier pour le back-office administrateur."""
    return _get_or_create_settings(db)


@router.patch("", response_model=ShopSettingsOut)
def update_admin_settings(
    payload: ShopSettingsUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CORE_SETTINGS_MANAGE)),
):
    """Met à jour les paramètres globaux de l'atelier et journalise l'opération."""
    cfg = _get_or_create_settings(db)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(cfg, field, value)
    db.add(
        AuditLog(
            user_id=admin.id,
            action="update_shop_settings",
            entity_type="shop_settings",
            entity_id="1",
        )
    )
    db.commit()
    db.refresh(cfg)
    return cfg

